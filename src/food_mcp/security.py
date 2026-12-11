"""Session storage (0600) and untrusted text sanitization against prompt injection."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_MD_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]+\)")


def sanitize_text(value: Any, max_len: int = 240) -> str:
    """Clean untrusted restaurant/menu strings before returning to the LLM."""
    if value is None:
        return ""
    text = str(value)
    text = _CONTROL_CHARS_RE.sub(" ", text)
    text = _MD_IMAGE_RE.sub("", text)
    text = " ".join(text.split())
    if len(text) > max_len:
        text = text[: max_len - 1] + "…"
    return text


class SessionStore:
    """File-backed per-platform session/token store with strict 0600 permissions."""

    def __init__(self, sessions_dir: Path) -> None:
        self._dir = sessions_dir
        self._dir.mkdir(parents=True, exist_ok=True, mode=0o700)

    def _path(self, platform: str) -> Path:
        safe = re.sub(r"[^a-z0-9_-]", "", platform.lower())
        return self._dir / f"{safe}.json"

    def load(self, platform: str) -> dict[str, Any] | None:
        path = self._path(platform)
        if not path.exists():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None

    def save(self, platform: str, payload: dict[str, Any]) -> Path:
        path = self._path(platform)
        tmp = path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2)
        except Exception:
            if tmp.exists():
                tmp.unlink(missing_ok=True)
            raise
        os.replace(tmp, path)
        os.chmod(path, 0o600)
        return path

    def clear(self, platform: str) -> bool:
        path = self._path(platform)
        if path.exists():
            path.unlink()
            return True
        return False
