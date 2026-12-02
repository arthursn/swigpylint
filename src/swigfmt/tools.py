"""Thin wrappers around the external tools (ruff, ty, clang-format)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path


class ToolError(RuntimeError):
    pass


def find_tool(name: str) -> str:
    """Prefer the tool installed next to the running interpreter (the project venv)."""
    exe = name + (".exe" if os.name == "nt" else "")
    local = Path(sys.executable).parent / exe
    if local.is_file():
        return str(local)
    found = shutil.which(name)
    if not found:
        raise ToolError(f"'{name}' not found; install it (e.g. `uv add --dev {name}`)")
    return found


def run(args: list[str], *, stdin: str | None = None, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        input=stdin,
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=cwd,
        check=False,
    )


def ruff_format(code: str, stdin_filename: Path) -> str:
    """Format ``code`` with the project's ruff configuration (found via ``stdin_filename``)."""
    proc = run([find_tool("ruff"), "format", "--stdin-filename", str(stdin_filename), "-"], stdin=code)
    if proc.returncode != 0:
        raise ToolError(proc.stderr.strip() or proc.stdout.strip())
    return proc.stdout


def ruff_sort_imports(code: str, stdin_filename: Path) -> str:
    """Sort imports (ruff's ``I`` rules) with the project's isort settings, like "Organize Imports"."""
    proc = run(
        [find_tool("ruff"), "check", "--select", "I", "--fix-only", "--stdin-filename", str(stdin_filename), "-"],
        stdin=code,
    )
    if proc.returncode != 0:
        raise ToolError(proc.stderr.strip() or proc.stdout.strip())
    return proc.stdout


def clang_format(code: str, assume_filename: Path) -> str:
    proc = run([find_tool("clang-format"), f"--assume-filename={assume_filename}"], stdin=code)
    if proc.returncode != 0:
        raise ToolError(proc.stderr.strip())
    return proc.stdout
