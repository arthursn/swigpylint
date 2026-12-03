"""Format embedded Python (ruff) and, optionally, C++ (clang-format) blocks in place."""

from __future__ import annotations

import re
import textwrap
from dataclasses import dataclass, field
from pathlib import Path

from .extract import Block, scan
from .shadow import has_code, min_indent
from .tools import ToolError, clang_format, ruff_format, ruff_sort_imports

# $1, $result, $1_dim0, $*1_type, $&1_ltype, $self ...
PLACEHOLDER_RE = re.compile(r"\$[*&]?\w+")
STATEMENT_PLACEHOLDER_RE = re.compile(r"^([ \t]*)(\$\w+)[ \t]*$", re.MULTILINE)

BEGIN, END = "// swigpylint:begin", "// swigpylint:end"

WRAPPERS = {
    "class": "class _swigpylint_:\n",
    "function": "def _swigpylint_(self):\n",
}


@dataclass
class FormatResult:
    text: str
    errors: list[tuple[int, str]] = field(default_factory=list)  # (line, message)

    @property
    def ok(self) -> bool:
        return not self.errors


def _format_python(content: str, context: str, py_name: Path, *, sort_imports: bool) -> str:
    indent = min_indent(content)
    body = textwrap.dedent(content)
    wrapper = WRAPPERS.get(context)
    code = body if wrapper is None else wrapper + textwrap.indent(body, "    ")
    if sort_imports:
        code = ruff_sort_imports(code, py_name)
    out = ruff_format(code, py_name)
    if wrapper is not None:
        out = textwrap.dedent(out.split("\n", 1)[1].lstrip("\n"))
    out = out.strip("\n") + "\n"
    if indent == 0 and context != "module":
        indent = 4
    return textwrap.indent(out, " " * indent)


def _format_cpp(content: str, context: str, cpp_name: Path) -> str:
    tokens: dict[str, str] = {}

    def protect_stmt(m: re.Match[str]) -> str:
        key = f"SWIGPYLINT_STMT_{len(tokens)}_"
        tokens[key + ";"] = m.group(2)
        return f"{m.group(1)}{key};"

    def protect(m: re.Match[str]) -> str:
        key = f"SWIGPYLINT_PH_{len(tokens)}_"
        tokens[key] = m.group(0)
        return key

    code = STATEMENT_PLACEHOLDER_RE.sub(protect_stmt, content)
    code = PLACEHOLDER_RE.sub(protect, code)
    if context == "body":
        # Marker comments stop clang-format from collapsing short bodies onto one line.
        wrapped = f"void swigpylint_wrap_() {{\n{BEGIN}\n{code}{END}\n}}\n"
        lines = clang_format(wrapped, cpp_name).split("\n")
        marks = [k for k, ln in enumerate(lines) if ln.strip() in (BEGIN, END)]
        if len(marks) != 2:
            raise ToolError("unexpected clang-format output for statement block")
        out = "\n".join(lines[marks[0] + 1 : marks[1]]) + "\n"
    else:
        out = clang_format(code, cpp_name)
    # Longest keys first so SWIGPYLINT_PH_1_ does not clobber SWIGPYLINT_PH_10_
    for key in sorted(tokens, key=len, reverse=True):
        out = out.replace(key, tokens[key])
    return out.strip("\n") + "\n"


def format_source(src: str, path: Path, *, cpp: bool = False, sort_imports: bool = True) -> FormatResult:
    """Return ``src`` with embedded blocks formatted. ``path`` is used for tool config discovery."""
    py_name = path.with_name(path.stem + "_i.py")
    cpp_name = path.with_name(path.stem + "_i.cpp")
    result = FormatResult(text=src)
    pieces: list[str] = []
    pos = 0
    for block in scan(src):
        if not block.multiline or block.lang not in ("python", "cpp"):
            continue
        if block.lang == "cpp" and not cpp:
            continue
        if block.lang == "python" and not has_code(src, block):
            continue
        assert block.content_start is not None and block.content_end is not None
        content = src[block.content_start : block.content_end]
        if not content.strip():
            continue
        try:
            new = (
                _format_python(content, block.context, py_name, sort_imports=sort_imports)
                if block.lang == "python"
                else _format_cpp(content, block.context, cpp_name)
            )
        except ToolError as exc:
            result.errors.append((block.content_line or block.line, _relabel(str(exc), block)))
            continue
        pieces.append(src[pos : block.content_start])
        pieces.append(new)
        pos = block.content_end
    pieces.append(src[pos:])
    result.text = "".join(pieces)
    return result


def _relabel(msg: str, block: Block) -> str:
    first = msg.splitlines()[0] if msg else "formatting failed"
    return f"cannot format {block.lang} block (%{block.directive}): {first}"
