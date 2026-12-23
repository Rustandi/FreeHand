"""Shared checks for accounts whose credentials stay with an installed CLI."""
from __future__ import annotations

import contextlib
import os
import shutil
from pathlib import Path

try:
    from . import auth
except ImportError:
    import auth


class Error(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def executable(name: str) -> str | None:
    # Finder does not inherit the shell's PATH. Never search relative to a project for a login helper.
    dirs = [d for d in os.get_exec_path() if os.path.isabs(d)]
    dirs.append(str(Path.home() / ".local" / "bin"))
    if os.name != "nt":
        dirs.extend(["/opt/homebrew/bin", "/usr/local/bin"])
    elif name == "agy" and os.environ.get("LOCALAPPDATA"):
        dirs.append(os.path.join(os.environ["LOCALAPPDATA"], "agy", "bin"))
    for directory in dirs:
        if os.path.isabs(directory):
            found = shutil.which(os.path.join(directory, name))
            if found:
                return found
    return None


class Verification:
    """Only a record of the last successful check, never an account identifier or a credential."""

    def __init__(self, filename: str):
        self.filename = filename

    def verified(self) -> bool:
        return (auth.home() / self.filename).is_file()

    def remember(self, ok: bool) -> None:
        # A read-only home must not mask a sign-in failure or interrupt an otherwise usable session.
        path = auth.home() / self.filename
        with contextlib.suppress(OSError):
            if ok:
                path.touch(mode=0o600)
            else:
                path.unlink(missing_ok=True)
