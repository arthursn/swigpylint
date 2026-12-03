"""Lint / type-check the embedded Python of a .i file via a shadow module."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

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
    source: str  # "ruff" | "ty" | "swigpylint"
    code: str
    message: str
    # {"message", "applicability", "edits": [{"line", "column", "end_line", "end_column", "content"}]}
    fix: dict | None = None

    def to_dict(self) -> dict:
        return asdict(self)

    def __str__(self) -> str:
        code = f"{self.code} " if self.code else ""
        return f"{self.path}:{self.line}:{self.column}: {self.severity}: [{self.source}] {code}{self.message}"


def shadow_path(path: Path, root: Path, suffix: str = "_i") -> Path:
    try:
        rel = path.resolve().relative_to(root.resolve())
        stem = "__".join(rel.with_suffix("").parts)
    except ValueError:
        stem = path.stem
    return root / ".swigpylint" / f"{stem}{suffix}.py"


def ensure_shadow_dir(root: Path) -> Path:
    out = root / ".swigpylint"
    out.mkdir(parents=True, exist_ok=True)
    gitignore = out / ".gitignore"
    if not gitignore.exists():
        gitignore.write_text("*\n", encoding="utf-8")
    return out


def write_shadow(src: str, path: Path, root: Path, module: str | None, symbols: Sequence[str] = ()) -> tuple[Shadow, Path]:
    shadow = build_shadow(src, scan(src), module=module, source_name=path.name, symbols=symbols)
    out = shadow_path(path, root)
    ensure_shadow_dir(root)
    out.write_text(shadow.text, encoding="utf-8")
    return shadow, out


def _mapped(
    shadow: Shadow,
    display: str,
    line: int,
    col: int,
    end_line: int,
    end_col: int,
    **kw: Any,
) -> Diagnostic | None:
    start = shadow.to_source(line, col)
    if start is None:
        return None  # diagnostic on a synthetic stub line
    end = shadow.to_source(end_line, end_col) or start
    return Diagnostic(display, start[0], start[1], end[0], end[1], **kw)


def _map_point(shadow: Shadow, line: int, col: int) -> tuple[int, int] | None:
    """Like ``Shadow.to_source`` but keeps line starts at column 1 and allows "start of the next line"."""
    lm = shadow.linemap
    if 1 <= line <= len(lm) and (origin := lm[line - 1]) is not None:
        return origin[0], 1 if col == 1 else max(1, col + origin[1])
    if col == 1 and 2 <= line <= len(lm) + 1 and (prev := lm[line - 2]) is not None:
        return prev[0] + 1, 1
    return None


def _shift_indent(text: str, delta: int) -> str:
    if delta == 0 or not text.strip():
        return text
    if delta > 0:
        return " " * delta + text
    return text[min(-delta, len(text) - len(text.lstrip(" "))) :]


def _map_fix(shadow: Shadow, fix: dict | None) -> dict | None:
    """Map a ruff fix from shadow to .i coordinates; None if it touches generated or rewritten lines."""
    if not fix or not fix.get("edits"):
        return None
    edits = []
    for e in fix["edits"]:
        (sl, sc), (el, ec) = (
            (e["location"]["row"], e["location"]["column"]),
            (e["end_location"]["row"], e["end_location"]["column"]),
        )
        first = shadow.linemap[sl - 1] if 1 <= sl <= len(shadow.linemap) else None
        if first is None:
            return None
        # Every touched shadow line must be a verbatim, contiguous line of the same block.
        for ln in range(sl, max(sl, el if ec > 1 else el - 1) + 1):
            origin = shadow.linemap[ln - 1] if ln <= len(shadow.linemap) else None
            if origin is None or origin[0] != first[0] + (ln - sl):
                return None
            # A rewritten (absolutized) line may only be deleted whole: its text differs from the .i.
            if ln - 1 in shadow.rewritten and not (e["content"] == "" and sc == 1 and ec == 1 and ln < el):
                return None
        start, end = _map_point(shadow, sl, sc), _map_point(shadow, el, ec)
        if start is None or end is None:
            return None
        delta = first[1]
        parts = e["content"].split("\n")
        parts = [p if k == 0 and sc != 1 else _shift_indent(p, delta) for k, p in enumerate(parts)]
        edits.append(
            {"line": start[0], "column": start[1], "end_line": end[0], "end_column": end[1], "content": "\n".join(parts)}
        )
    return {"message": fix.get("message") or "", "applicability": fix.get("applicability", "safe"), "edits": edits}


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
            d.fix = _map_fix(shadow, item.get("fix"))
            diags.append(d)
    return diags


def _strip_prefix(message: str, code: str) -> str:
    prefix = f"{code}: "
    return message[len(prefix) :] if code and message.startswith(prefix) else message


TY_SEVERITY = {"blocker": "error", "critical": "error", "major": "error", "minor": "warning", "info": "warning"}


def run_ty(shadow: Shadow, file: Path, display: str, root: Path, python: str | None = None) -> list[Diagnostic]:
    cmd = [find_tool("ty"), "check", "--output-format", "gitlab", "--no-progress"]
    if python:
        cmd += ["--python", python]
    proc = run([*cmd, str(file)], cwd=root)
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
    python: str | None = None,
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
        diags += run_ty(shadow, file, display, root, python)
    diags.sort(key=lambda d: (d.line, d.column, d.source))
    return diags
