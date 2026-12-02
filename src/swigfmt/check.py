"""Lint / type-check the embedded Python of a .i file via a shadow module."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

from .extract import scan
from .shadow import Shadow, build_shadow
from .tools import ToolError, find_tool, run


@dataclass
class Diagnostic:
    path: str
    line: int
    column: int
    end_line: int
    end_column: int
    severity: str  # "error" | "warning"
    source: str  # "ruff" | "ty" | "swigfmt"
    code: str
    message: str

    def to_dict(self) -> dict:
        return asdict(self)

    def __str__(self) -> str:
        code = f"{self.code} " if self.code else ""
        return f"{self.path}:{self.line}:{self.column}: {self.severity}: [{self.source}] {code}{self.message}"


def shadow_path(path: Path, root: Path) -> Path:
    try:
        rel = path.resolve().relative_to(root.resolve())
        stem = "__".join(rel.with_suffix("").parts)
    except ValueError:
        stem = path.stem
    return root / ".swigfmt" / f"{stem}_i.py"


def write_shadow(src: str, path: Path, root: Path, module: str | None, symbols: Sequence[str] = ()) -> tuple[Shadow, Path]:
    shadow = build_shadow(src, scan(src), module=module, source_name=path.name, symbols=symbols)
    out = shadow_path(path, root)
    out.parent.mkdir(parents=True, exist_ok=True)
    gitignore = out.parent / ".gitignore"
    if not gitignore.exists():
        gitignore.write_text("*\n", encoding="utf-8")
    out.write_text(shadow.text, encoding="utf-8")
    return shadow, out


def _mapped(
    shadow: Shadow,
    display: str,
    line: int,
    col: int,
    end_line: int,
    end_col: int,
    **kw: str,
) -> Diagnostic | None:
    start = shadow.to_source(line, col)
    if start is None:
        return None  # diagnostic on a synthetic stub line
    end = shadow.to_source(end_line, end_col) or start
    return Diagnostic(display, start[0], start[1], end[0], end[1], **kw)


# Same split as ruff's language server: only these rules (and syntax errors) are errors.
# Ruff's JSON "severity" field says "error" for every rule, so it can't be used.
# Syntax errors have code None in older ruff and "invalid-syntax" in newer ruff.
RUFF_ERROR_CODES = {"F821", "E902", "invalid-syntax"}


def run_ruff(shadow: Shadow, file: Path, display: str, root: Path) -> list[Diagnostic]:
    proc = run([find_tool("ruff"), "check", "--no-fix", "--output-format", "json", str(file)], cwd=root)
    if proc.returncode not in (0, 1):
        raise ToolError(proc.stderr.strip())
    diags = []
    for item in json.loads(proc.stdout or "[]"):
        loc, end = item["location"], item.get("end_location") or item["location"]
        code = item.get("code")
        d = _mapped(
            shadow,
            display,
            loc["row"],
            loc["column"],
            end["row"],
            end["column"],
            severity="error" if not code or code in RUFF_ERROR_CODES else "warning",
            source="ruff",
            code=code or "syntax-error",
            message=item["message"],
        )
        if d:
            diags.append(d)
    return diags


def _strip_prefix(message: str, code: str) -> str:
    prefix = f"{code}: "
    return message[len(prefix) :] if code and message.startswith(prefix) else message


TY_SEVERITY = {"blocker": "error", "critical": "error", "major": "error", "minor": "warning", "info": "warning"}


def run_ty(shadow: Shadow, file: Path, display: str, root: Path) -> list[Diagnostic]:
    proc = run([find_tool("ty"), "check", "--output-format", "gitlab", "--no-progress", str(file)], cwd=root)
    if proc.returncode not in (0, 1):
        raise ToolError(proc.stderr.strip() or proc.stdout.strip())
    diags = []
    for item in json.loads(proc.stdout or "[]"):
        pos = item["location"].get("positions") or {}
        begin = pos.get("begin") or {"line": item["location"].get("lines", {}).get("begin", 1), "column": 1}
        end = pos.get("end") or begin
        d = _mapped(
            shadow,
            display,
            begin["line"],
            begin.get("column", 1),
            end["line"],
            end.get("column", 1),
            severity=TY_SEVERITY.get(item.get("severity", "major"), "error"),
            source="ty",
            code=item.get("check_name", ""),
            message=_strip_prefix(item.get("description", ""), item.get("check_name", "")),
        )
        if d:
            diags.append(d)
    return diags


def check_file(
    path: Path,
    root: Path,
    *,
    module: str | None,
    symbols: Sequence[str] = (),
    display: str | None = None,
    use_ruff: bool = True,
    use_ty: bool = True,
) -> list[Diagnostic]:
    display = display or str(path)
    src = path.read_text(encoding="utf-8")
    shadow, file = write_shadow(src, path, root, module, symbols)
    diags: list[Diagnostic] = []
    if use_ruff:
        diags += run_ruff(shadow, file, display, root)
    if use_ty:
        diags += run_ty(shadow, file, display, root)
    diags.sort(key=lambda d: (d.line, d.column, d.source))
    return diags
