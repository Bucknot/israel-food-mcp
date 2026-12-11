"""Deterministic SQLite-backed venue delivery watcher with zero-LLM-token background polling."""

from __future__ import annotations

import argparse
import asyncio
import os
import random
import secrets
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Awaitable, Callable

from .adapters import (
    CibusProvider,
    MishlohaProvider,
    ProviderRegistry,
    TenbisProvider,
    WoltProvider,
)
from .config import FoodConfig
from .models import PlatformId, VenueAvailability, VenueWatch
from .security import SessionStore

NotifyCallback = Callable[[bool, VenueWatch, VenueAvailability | None], Awaitable[None]]


def _send_notification(channel: str, target: str, message: str) -> None:
    """Deliver notification via configurable CLI hook (`FOOD_NOTIFY_CMD`, best-effort, 15s timeout).

    Example: FOOD_NOTIFY_CMD="my-notify --channel {channel} --target {target} -m {message}"
    """
    import os
    import shlex

    if not target:
        return
    cmd_template = os.environ.get("FOOD_NOTIFY_CMD", "").strip()
    if not cmd_template:
        return
    try:
        argv = [
            part.format(channel=channel, target=target, message=message)
            for part in shlex.split(cmd_template)
        ]
        subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
            check=False,
        )
    except Exception:
        pass


async def default_notifier(opened: bool, watch: VenueWatch, avail: VenueAvailability | None) -> None:
    if not watch.notify_target:
        return
    if opened:
        eta = f" | זמן משוער: {avail.eta_minutes} דק׳" if avail and avail.eta_minutes else ""
        fee = f" | משלוח: ₪{avail.delivery_fee_nis:.0f}" if avail and avail.delivery_fee_nis is not None else ""
        url_line = f"\n{avail.url}" if avail and avail.url else ""
        msg = (
            f"🍽️ {watch.venue_name} ({watch.platform.value}) נפתחה עכשיו למשלוחים!{eta}{fee}{url_line}\n"
            f"רוצה שאפתח תפריט או אבנה סל מוכן לאישור?"
        )
    else:
        reason = watch.last_reason or "unavailable"
        msg = (
            f"⏱️ המעקב אחר {watch.venue_name} ({watch.platform.value}) הסתיים לאחר {watch.timeout_minutes} דק׳ "
            f"({watch.checks_count} בדיקות) — עדיין לא נפתחו משלוחים ({reason})."
        )
    await asyncio.to_thread(_send_notification, watch.notify_channel, watch.notify_target, msg)


class WatchManager:
    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS venue_watches (
                    watch_id TEXT PRIMARY KEY,
                    platform TEXT NOT NULL,
                    venue_id TEXT NOT NULL,
                    venue_name TEXT NOT NULL,
                    lat REAL NOT NULL,
                    lon REAL NOT NULL,
                    interval_seconds INTEGER NOT NULL,
                    timeout_minutes INTEGER NOT NULL,
                    status TEXT NOT NULL CHECK (status IN ('active', 'opened', 'timed_out', 'cancelled', 'error')),
                    checks_count INTEGER NOT NULL DEFAULT 0,
                    last_reason TEXT,
                    last_status_text TEXT,
                    created_at INTEGER NOT NULL,
                    last_checked_at INTEGER,
                    expires_at INTEGER NOT NULL,
                    notify_channel TEXT NOT NULL DEFAULT 'telegram',
                    notify_target TEXT,
                    worker_pid INTEGER
                )
                """
            )

    @staticmethod
    def _row_to_model(row: sqlite3.Row) -> VenueWatch:
        return VenueWatch(
            watch_id=row["watch_id"],
            platform=PlatformId(row["platform"]),
            venue_id=row["venue_id"],
            venue_name=row["venue_name"],
            lat=float(row["lat"]),
            lon=float(row["lon"]),
            interval_seconds=int(row["interval_seconds"]),
            timeout_minutes=int(row["timeout_minutes"]),
            status=row["status"],
            checks_count=int(row["checks_count"]),
            last_reason=row["last_reason"],
            last_status_text=row["last_status_text"],
            created_at_epoch=int(row["created_at"]),
            last_checked_at_epoch=int(row["last_checked_at"]) if row["last_checked_at"] is not None else None,
            expires_at_epoch=int(row["expires_at"]),
            notify_channel=row["notify_channel"],
            notify_target=row["notify_target"],
            worker_pid=int(row["worker_pid"]) if row["worker_pid"] is not None else None,
        )

    def create_watch(
        self,
        *,
        platform: PlatformId,
        venue_id: str,
        venue_name: str,
        lat: float,
        lon: float,
        interval_seconds: int = 60,
        timeout_minutes: int = 60,
        notify_channel: str = "telegram",
        notify_target: str | None = "1190629016",
        initial_reason: str | None = None,
        initial_status_text: str | None = None,
        spawn_worker: bool = True,
    ) -> VenueWatch:
        interval = max(15, min(int(interval_seconds), 300))
        timeout = max(1, min(int(timeout_minutes), 240))
        now = int(time.time())
        expires = now + timeout * 60
        watch_id = f"wch_{secrets.token_hex(5)}"

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO venue_watches(
                    watch_id, platform, venue_id, venue_name, lat, lon,
                    interval_seconds, timeout_minutes, status, checks_count,
                    last_reason, last_status_text, created_at, last_checked_at,
                    expires_at, notify_channel, notify_target
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', 1, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    watch_id,
                    platform.value,
                    venue_id,
                    venue_name,
                    float(lat),
                    float(lon),
                    interval,
                    timeout,
                    initial_reason,
                    initial_status_text,
                    now,
                    now,
                    expires,
                    notify_channel,
                    notify_target,
                ),
            )

        if spawn_worker:
            pid = self._spawn_detached_worker(watch_id)
            with self._connect() as conn:
                conn.execute("UPDATE venue_watches SET worker_pid = ? WHERE watch_id = ?", (pid, watch_id))

        watch = self.get_watch(watch_id)
        assert watch is not None
        return watch

    def _spawn_detached_worker(self, watch_id: str) -> int:
        worker_bin = Path(sys.executable).parent / "food-watch"
        cmd = (
            [str(worker_bin), "--watch-id", watch_id, "--db-path", str(self._db_path)]
            if worker_bin.exists()
            else [sys.executable, "-m", "food_mcp.watcher", "--watch-id", watch_id, "--db-path", str(self._db_path)]
        )
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return int(proc.pid)

    def get_watch(self, watch_id: str) -> VenueWatch | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM venue_watches WHERE watch_id = ?", (watch_id,)).fetchone()
        return self._row_to_model(row) if row else None

    def list_watches(self, active_only: bool = False, limit: int = 20) -> list[VenueWatch]:
        q = "SELECT * FROM venue_watches "
        if active_only:
            q += "WHERE status = 'active' "
        q += "ORDER BY created_at DESC LIMIT ?"
        with self._connect() as conn:
            rows = conn.execute(q, (limit,)).fetchall()
        return [self._row_to_model(r) for r in rows]

    def cancel_watch(self, watch_id: str) -> VenueWatch | None:
        watch = self.get_watch(watch_id)
        if not watch:
            return None
        with self._connect() as conn:
            conn.execute(
                "UPDATE venue_watches SET status = 'cancelled' WHERE watch_id = ? AND status = 'active'",
                (watch_id,),
            )
        if watch.worker_pid:
            try:
                os.kill(watch.worker_pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            except PermissionError:
                pass
        return self.get_watch(watch_id)

    def _record_poll(
        self,
        watch_id: str,
        *,
        status: str | None = None,
        reason: str | None = None,
        status_text: str | None = None,
        venue_name: str | None = None,
    ) -> VenueWatch | None:
        now = int(time.time())
        with self._connect() as conn:
            if status:
                conn.execute(
                    """
                    UPDATE venue_watches
                    SET checks_count = checks_count + 1,
                        last_checked_at = ?,
                        last_reason = COALESCE(?, last_reason),
                        last_status_text = COALESCE(?, last_status_text),
                        venue_name = COALESCE(?, venue_name),
                        status = ?
                    WHERE watch_id = ? AND status = 'active'
                    """,
                    (now, reason, status_text, venue_name, status, watch_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE venue_watches
                    SET checks_count = checks_count + 1,
                        last_checked_at = ?,
                        last_reason = COALESCE(?, last_reason),
                        last_status_text = COALESCE(?, last_status_text),
                        venue_name = COALESCE(?, venue_name)
                    WHERE watch_id = ? AND status = 'active'
                    """,
                    (now, reason, status_text, venue_name, watch_id),
                )
        return self.get_watch(watch_id)

    async def run_watch_loop(
        self,
        watch_id: str,
        registry: ProviderRegistry,
        *,
        notifier: NotifyCallback = default_notifier,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
        jitter: bool = True,
    ) -> VenueWatch | None:
        """Poll the provider until venue opens for home delivery, times out, or is cancelled."""
        while True:
            watch = self.get_watch(watch_id)
            if not watch or watch.status != "active":
                return watch

            now = time.time()
            remaining = watch.expires_at_epoch - now
            if remaining <= 0:
                updated = self._record_poll(watch_id, status="timed_out")
                if updated and updated.status == "timed_out":
                    await notifier(False, updated, None)
                return updated

            wait_s = float(watch.interval_seconds)
            if jitter:
                wait_s *= random.uniform(0.9, 1.1)
            wait_s = min(wait_s, max(0.0, remaining))
            if wait_s > 0:
                await sleep_fn(wait_s)

            # Re-check cancellation after waking
            watch = self.get_watch(watch_id)
            if not watch or watch.status != "active":
                return watch

            provider = registry.get(watch.platform)
            avail: VenueAvailability | None = None
            try:
                avail = await provider.check_availability(watch.venue_id, watch.lat, watch.lon)
            except Exception as exc:
                self._record_poll(watch_id, reason="poll_error", status_text=str(exc)[:140])
                continue

            if avail.deliverable_now:
                updated = self._record_poll(
                    watch_id,
                    status="opened",
                    reason=avail.reason,
                    status_text=avail.status_text,
                    venue_name=avail.venue_name,
                )
                if updated and updated.status == "opened":
                    await notifier(True, updated, avail)
                return updated

            if time.time() >= watch.expires_at_epoch:
                updated = self._record_poll(
                    watch_id,
                    status="timed_out",
                    reason=avail.reason,
                    status_text=avail.status_text,
                    venue_name=avail.venue_name,
                )
                if updated and updated.status == "timed_out":
                    await notifier(False, updated, avail)
                return updated

            self._record_poll(
                watch_id,
                reason=avail.reason,
                status_text=avail.status_text,
                venue_name=avail.venue_name,
            )


def main() -> None:
    parser = argparse.ArgumentParser(description="food-mcp background venue availability watcher")
    parser.add_argument("--watch-id", required=True)
    parser.add_argument("--db-path", default=None)
    args = parser.parse_args()

    cfg = FoodConfig.load()
    db_path = Path(args.db_path) if args.db_path else cfg.db_path
    sessions = SessionStore(cfg.sessions_dir)
    registry = ProviderRegistry()
    registry.register(WoltProvider(cfg, sessions))
    registry.register(CibusProvider(cfg, sessions))
    registry.register(TenbisProvider(cfg, sessions))
    registry.register(MishlohaProvider())

    mgr = WatchManager(db_path)
    asyncio.run(mgr.run_watch_loop(args.watch_id, registry))


if __name__ == "__main__":
    main()
