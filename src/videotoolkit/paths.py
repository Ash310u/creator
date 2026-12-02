"""Folder restrictions: tools may only touch files inside approved folders.

Approved folders are the server's working directory (normally the folder
Claude Code was started in) plus any listed in VTK_ROOTS, separated by the
OS path separator (':' on Linux and macOS, ';' on Windows).
"""

from __future__ import annotations

import os
from pathlib import Path


class PathNotAllowed(PermissionError):
    pass


def allowed_roots() -> list[Path]:
    roots = [Path.cwd()]
    extra = os.environ.get("VTK_ROOTS", "")
    roots += [Path(p).expanduser() for p in extra.split(os.pathsep) if p.strip()]
    return [r.resolve() for r in roots]


def resolve(path: str | Path, *, must_exist: bool = False) -> Path:
    """Resolve a user-supplied path and check it is inside an approved folder.

    Symlinks are resolved first, so a link cannot point outside the roots.
    """
    p = Path(path).expanduser()
    if not p.is_absolute():
        p = Path.cwd() / p
    p = p.resolve()
    roots = allowed_roots()
    if not any(p == r or p.is_relative_to(r) for r in roots):
        listed = ", ".join(str(r) for r in roots)
        raise PathNotAllowed(
            f"{p} is outside the approved folders ({listed}). "
            "Start Claude Code in a folder that contains the footage, or add the folder to VTK_ROOTS."
        )
    if must_exist and not p.exists():
        raise FileNotFoundError(f"{p} does not exist")
    return p
