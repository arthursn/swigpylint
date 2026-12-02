"""Locate embedded Python / C++ code blocks inside a SWIG interface file.

This is deliberately a small scanner rather than a SWIG parser. It understands
just enough structure to:

* find ``%{ ... %}`` code regions and the directive that owns them
  (``%pythoncode``, ``%pythonbegin``, ``%inline``, ``%typemap`` ...),
* find ``{ ... }`` bodies of ``%typemap`` / ``%exception`` / ``%fragment``,
* know whether a block sits inside ``%extend NAME { ... }`` (so Python code is
  class-body code), including ``%extend`` inside ``%define`` macros.
"""

from __future__ import annotations

import bisect
import re
from dataclasses import dataclass, field

__all__ = ["Block", "SwigScanError", "scan"]

DIRECTIVE_RE = re.compile(r"%([A-Za-z_]\w*)")
DEFINE_RE = re.compile(r"%define\s+(\w+)\s*(?:\(([^)]*)\))?")
IDENT_RE = re.compile(r"[A-Za-z_]\w*")

# Python directives -> context of the embedded code.
PYTHON_DIRECTIVES = {
    "pythoncode": "module",
    "pythonbegin": "module",
    "pythonprepend": "function",
    "pythonappend": "function",
}
# Directives whose code is C++ statements (function-body like).
CPP_BODY_DIRECTIVES = {"typemap", "exception", "feature"}
# Directives whose code is top-level C++.
CPP_TOPLEVEL_DIRECTIVES = {"inline", "header", "wrapper", "init", "runtime", "begin", "fragment"}
# Directives that may own an %{ %} / { } block.
CODE_DIRECTIVES = set(PYTHON_DIRECTIVES) | CPP_BODY_DIRECTIVES | CPP_TOPLEVEL_DIRECTIVES | {"insert"}


class SwigScanError(ValueError):
    def __init__(self, message: str, line: int) -> None:
        super().__init__(f"line {line}: {message}")
        self.line = line


@dataclass
class Block:
    """An embedded code region.

    ``open_end`` / ``close_start`` are offsets of the raw content (just after
    the opening ``%{``/``{`` and at the closing ``%}``/``}``).
    """

    directive: str  # e.g. "pythoncode", "typemap", "header" (bare %{ %})
    lang: str  # "python" | "cpp"
    context: str  # python: module|class|function ; cpp: toplevel|body
    open_end: int
    close_start: int
    line: int  # 1-based line of the opening delimiter
    delimiter: str  # "%{}" or "{}"
    extend_name: str | None = None  # raw %extend target, e.g. "ns::Widget"
    base: str | None = None  # Python class name usable as stub base, if resolvable
    in_macro: bool = False
    # Whole-line content region (filled by scan); None when the block is inline
    content_start: int | None = field(default=None, repr=False)
    content_end: int | None = field(default=None, repr=False)
    content_line: int | None = None  # 1-based line of first content line

    @property
    def multiline(self) -> bool:
        return self.content_start is not None


def _skip_string(src: str, i: int, quote: str) -> int:
    n = len(src)
    i += 1
    while i < n:
        c = src[i]
        if c == "\\":
            i += 2
            continue
        if c == quote or c == "\n":
            return i + 1
        i += 1
    return n


def _match_brace(src: str, i: int, line_of) -> int:
    """Return offset of the ``}`` matching ``src[i] == '{'`` (C-like lexing)."""
    depth = 0
    n = len(src)
    j = i
    while j < n:
        if src.startswith("/*", j):
            k = src.find("*/", j + 2)
            j = n if k < 0 else k + 2
            continue
        if src.startswith("//", j):
            k = src.find("\n", j)
            j = n if k < 0 else k
            continue
        c = src[j]
        if c in "\"'":
            j = _skip_string(src, j, c)
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return j
        j += 1
    raise SwigScanError("unbalanced '{'", line_of(i))


@dataclass
class _Pending:
    name: str
    end: int  # offset just after the directive name


@dataclass
class _Extend:
    name: str
    base: str | None


def _classify(pending: _Pending | None, src: str, opener: int) -> tuple[str, str, str]:
    """Return (directive, lang, context) for a block opened at ``opener``."""
    if pending is None or pending.name not in CODE_DIRECTIVES:
        return "header", "cpp", "toplevel"
    name = pending.name
    args = src[pending.end : opener]
    if name in PYTHON_DIRECTIVES:
        return name, "python", PYTHON_DIRECTIVES[name]
    if name == "insert":
        if '"python"' in args or '"shadow"' in args:
            return name, "python", "module"
        return name, "cpp", "toplevel"
    if name == "feature":
        for kind in ("pythonprepend", "pythonappend"):
            if f'"{kind}"' in args:
                return name, "python", "function"
        if '"shadow"' in args:
            return name, "python", "class"
    if name in CPP_BODY_DIRECTIVES:
        return name, "cpp", "body"
    return name, "cpp", "toplevel"


def _resolve_base(name: str, macro_params: set[str] | None) -> str | None:
    last = name.split("::")[-1].strip()
    if not IDENT_RE.fullmatch(last):
        return None  # templates etc. - Python name unknown
    if macro_params and (last in macro_params or name in macro_params):
        return None
    return last


def scan(src: str) -> list[Block]:
    line_starts = [0] + [m.end() for m in re.finditer(r"\n", src)]

    def line_of(off: int) -> int:
        return bisect.bisect_right(line_starts, off)

    blocks: list[Block] = []
    stack: list[_Extend | None] = []
    pending: _Pending | None = None
    macro_params: set[str] | None = None
    in_macro = False
    n = len(src)
    i = 0

    def current_extend() -> _Extend | None:
        for entry in reversed(stack):
            if entry is not None:
                return entry
        return None

    def add_block(opener: int, open_end: int, close_start: int, delimiter: str) -> None:
        directive, lang, context = _classify(pending, src, opener)
        ext = current_extend()
        if lang == "python" and context == "module" and ext is not None:
            context = "class"
        blocks.append(
            Block(
                directive=directive,
                lang=lang,
                context=context,
                open_end=open_end,
                close_start=close_start,
                line=line_of(opener),
                delimiter=delimiter,
                extend_name=ext.name if ext else None,
                base=ext.base if ext else None,
                in_macro=in_macro,
            )
        )

    while i < n:
        if src.startswith("/*", i):
            k = src.find("*/", i + 2)
            i = n if k < 0 else k + 2
            continue
        if src.startswith("//", i):
            k = src.find("\n", i)
            i = n if k < 0 else k
            continue
        c = src[i]
        if c == '"':
            i = _skip_string(src, i, c)
            continue
        if src.startswith("%{", i):
            k = src.find("%}", i + 2)
            if k < 0:
                raise SwigScanError("unterminated '%{'", line_of(i))
            add_block(i, i + 2, k, "%{}")
            pending = None
            i = k + 2
            continue
        if c == "%":
            m = DIRECTIVE_RE.match(src, i)
            if m:
                name = m.group(1)
                if name == "define":
                    dm = DEFINE_RE.match(src, i)
                    params = dm.group(2) if dm else None
                    macro_params = {p.strip() for p in params.split(",")} if params else set()
                    in_macro = True
                    pending = None
                    i = dm.end() if dm else m.end()
                    continue
                if name == "enddef":
                    macro_params = None
                    in_macro = False
                    pending = None
                    i = m.end()
                    continue
                pending = _Pending(name, m.end())
                i = m.end()
                continue
        if c == "{":
            if pending is not None and pending.name == "extend":
                ext_name = src[pending.end : i].strip()
                stack.append(_Extend(ext_name, _resolve_base(ext_name, macro_params)) if ext_name else None)
                pending = None
                i += 1
                continue
            if pending is not None and pending.name in CODE_DIRECTIVES:
                k = _match_brace(src, i, line_of)
                add_block(i, i + 1, k, "{}")
                pending = None
                i = k + 1
                continue
            stack.append(None)
            pending = None
            i += 1
            continue
        if c == "}":
            if stack:
                stack.pop()
            pending = None
            i += 1
            continue
        if c == ";":
            pending = None
        i += 1

    for b in blocks:
        nl = src.find("\n", b.open_end)
        if nl < 0 or nl >= b.close_start or src[b.open_end : nl].strip():
            continue
        close_line_start = src.rfind("\n", 0, b.close_start) + 1
        if src[close_line_start : b.close_start].strip():
            continue
        b.content_start = nl + 1
        b.content_end = close_line_start
        b.content_line = line_of(nl + 1)
    return blocks
