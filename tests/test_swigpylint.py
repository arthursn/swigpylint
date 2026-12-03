from __future__ import annotations

import shutil
import textwrap
from pathlib import Path

import pytest

from swigpylint.extract import scan
from swigpylint.fmt import format_source
from swigpylint.shadow import build_shadow

SAMPLE = textwrap.dedent(
    """\
    %module demo

    %{
    #include "demo.h"
    %}

    %exception {
        try {
            $action
        } catch(...) {
            SWIG_exception(SWIG_RuntimeError, "Unknown exception");
        }
    }

    %typemap(out) double [ANY] {
      $result = PyTuple_New($1_dim0);
    }

    %define ADD_COPY(TYPE)
    %extend TYPE {
    %pythoncode %{
        def __copy__(self):
            return self.__class__(self)
    %}
    }
    %enddef

    %pythonbegin %{
    from . import _helpers
    %}

    %extend ns::Foo {
        int twice() { return 2 * $self->x; }
    %pythoncode %{
        def hello(self, name: str) -> str:
            return f"hi {name}"  # comment with } and %
    %}
    };

    %inline %{
    void Check() {}
    %}

    %pythoncode %{
    x = Foo().hello(
        "a"
    )
    %}
    """
)


def kinds(src: str) -> list[tuple[str, str, str, str | None]]:
    return [(b.directive, b.lang, b.context, b.base) for b in scan(src)]


def test_scan_finds_all_blocks_with_context():
    assert kinds(SAMPLE) == [
        ("header", "cpp", "toplevel", None),
        ("exception", "cpp", "body", None),
        ("typemap", "cpp", "body", None),
        ("pythoncode", "python", "class", None),  # macro param TYPE -> unknown base
        ("pythonbegin", "python", "module", None),
        ("pythoncode", "python", "class", "Foo"),
        ("inline", "cpp", "toplevel", None),
        ("pythoncode", "python", "module", None),
    ]
    assert all(b.multiline for b in scan(SAMPLE))


def test_scan_ignores_directives_in_comments_and_code():
    src = "/* %pythoncode %{ no %} */\n// %extend X {\n%{\n// %pythoncode\n%}\n"
    assert kinds(src) == [("header", "cpp", "toplevel", None)]


def test_shadow_maps_lines_back_and_absolutizes_imports():
    shadow = build_shadow(SAMPLE, scan(SAMPLE), module="pkg.demo.demo")
    text = shadow.text
    assert "from pkg.demo import _helpers" in text
    assert "from pkg.demo.demo import *" in text
    assert "class _swigpylint_Foo_L" in text and "(Foo):" in text
    src_lines = SAMPLE.splitlines()
    for k, origin in enumerate(shadow.linemap, 1):
        if origin is None:
            continue
        shadow_line = shadow.lines[k - 1]
        if shadow_line.strip() and "from pkg" not in shadow_line:
            line, _ = shadow.to_source(k, 1) or (0, 0)
            assert src_lines[line - 1].strip() == shadow_line.strip()
    # Column mapping: "hello" is at column 9 in the .i file and in the shadow
    k = next(i for i, ln in enumerate(shadow.lines, 1) if "def hello" in ln)
    col = shadow.lines[k - 1].index("hello") + 1
    line, mapped_col = shadow.to_source(k, col)  # ty: ignore[not-iterable]
    assert src_lines[line - 1][mapped_col - 1 :].startswith("hello")


@pytest.mark.skipif(shutil.which("ruff") is None, reason="ruff not installed")
def test_format_python_is_idempotent_and_keeps_indent(tmp_path: Path):
    path = tmp_path / "demo.i"
    first = format_source(SAMPLE, path)
    assert first.ok, first.errors
    assert 'x = Foo().hello("a")\n' in first.text
    assert "\n    def hello(self, name: str) -> str:\n" in first.text
    assert "$action" in first.text  # C++ untouched without cpp=True
    assert format_source(first.text, path).text == first.text


@pytest.mark.skipif(shutil.which("ruff") is None, reason="ruff not installed")
def test_format_reports_python_syntax_errors(tmp_path: Path):
    src = "%pythoncode %{\ndef broken(:\n%}\n"
    res = format_source(src, tmp_path / "bad.i")
    assert res.text == src
    assert res.errors and res.errors[0][0] == 2


@pytest.mark.skipif(shutil.which("clang-format") is None, reason="clang-format not installed")
def test_format_cpp_preserves_swig_placeholders(tmp_path: Path):
    res = format_source(SAMPLE, tmp_path / "demo.i", cpp=True)
    assert res.ok, res.errors
    for token in ("$action", "$result", "$1_dim0"):
        assert token in res.text
    assert "SWIGPYLINT_" not in res.text
    assert format_source(res.text, tmp_path / "demo.i", cpp=True).text == res.text


def _ruff_or_skip() -> None:
    from swigpylint.tools import ToolError, find_tool

    try:
        find_tool("ruff")
    except ToolError:
        pytest.skip("ruff not available")


def test_check_ruff_severities(tmp_path: Path):
    from swigpylint.check import check_file

    _ruff_or_skip()
    lint = tmp_path / "lint.i"
    lint.write_text("%module lint\n%pythoncode %{\nimport os\nprint(undefined_name)\n%}\n", encoding="utf-8")
    sev = {d.code: d.severity for d in check_file(lint, tmp_path, module=None, use_ty=False)}
    assert sev.get("F401") == "warning"
    assert sev.get("F821") == "error"

    bad = tmp_path / "bad.i"
    bad.write_text("%module bad\n%pythoncode %{\ndef f(:\n    pass\n%}\n", encoding="utf-8")
    diags = check_file(bad, tmp_path, module=None, use_ty=False)
    assert any(d.code in ("syntax-error", "invalid-syntax") and d.severity == "error" for d in diags)


@pytest.mark.skipif(shutil.which("ruff") is None, reason="ruff not installed")
def test_format_sorts_imports_by_default(tmp_path: Path):
    src = "%pythoncode %{\nimport sys\nimport os\n%}\n%extend Foo {\n%pythoncode %{\n    def f(self):\n        import sys\n        import os\n%}\n};\n"
    path = tmp_path / "demo.i"
    res = format_source(src, path)
    assert res.ok, res.errors
    assert "import os\nimport sys\n" in res.text
    assert "        import os\n        import sys\n" in res.text
    assert format_source(res.text, path).text == res.text
    assert "import sys\nimport os\n" in format_source(src, path, sort_imports=False).text


def test_check_symbols_are_defined(tmp_path: Path):
    from swigpylint.check import check_file

    _ruff_or_skip()
    path = tmp_path / "sym.i"
    path.write_text("%module sym\n%pythoncode %{\ndef f():\n    return _symcore.x + Missing\n%}\n", encoding="utf-8")
    codes = [d.message for d in check_file(path, tmp_path, module=None, symbols=["_symcore"], use_ty=False)]
    assert codes == ["Undefined name `Missing`"]


def test_shadow_rejects_invalid_symbols():
    with pytest.raises(ValueError, match="not-a-name"):
        build_shadow("", [], symbols=["not-a-name"])


def _apply(src: str, edits: list[dict]) -> str:
    lines = src.splitlines(keepends=True)
    starts = [0]
    for ln in lines:
        starts.append(starts[-1] + len(ln))

    def offset(line: int, col: int) -> int:
        return starts[line - 1] + col - 1

    for e in sorted(edits, key=lambda e: (e["line"], e["column"]), reverse=True):
        a, b = offset(e["line"], e["column"]), offset(e["end_line"], e["end_column"])
        src = src[:a] + e["content"] + src[b:]
    return src


def test_check_maps_ruff_fixes_to_interface(tmp_path: Path):
    from swigpylint.check import check_file

    _ruff_or_skip()
    (tmp_path / "pyproject.toml").write_text('[tool.ruff.lint]\nselect = ["F", "I"]\n', encoding="utf-8")
    src = textwrap.dedent(
        """\
        %module fx
        %pythonbegin %{
        from . import _helper
        %}
        %pythoncode %{
            import os
            X = 1
        %}
        %extend Foo {
        %pythoncode %{
                def f(self):
                    import sys
                    import json
                    return json, sys
        %}
        };
        """
    )
    path = tmp_path / "fx.i"
    path.write_text(src, encoding="utf-8")
    diags = {d.code: d for d in check_file(path, tmp_path, module="pkg.fx", use_ty=False)}

    by_line = {d.line: d for d in check_file(path, tmp_path, module="pkg.fx", use_ty=False) if d.code == "F401"}
    # The absolutized `from . import` line can still be deleted whole.
    assert "from . import _helper" not in _apply(src, by_line[3].fix["edits"])
    fixed = _apply(src, by_line[6].fix["edits"])
    assert "import os" not in fixed and "    X = 1\n" in fixed

    sort = _apply(src, diags["I001"].fix["edits"])
    assert "            import json\n            import sys\n            return json, sys\n" in sort


def test_shadow_editor_json_from_stdin(tmp_path: Path, monkeypatch, capsys):
    import io
    import json

    from swigpylint.cli import main

    (tmp_path / "pyproject.toml").write_text("[tool.swigpylint]\n", encoding="utf-8")
    path = tmp_path / "ed.i"
    src = "%module ed\n%pythoncode %{\n    def f():\n        return 1\n%}\n"
    monkeypatch.setattr("sys.stdin", io.StringIO(src))
    assert main(["shadow", "--stdin-filename", str(path), "--editor", "--output-format", "json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["path"] == str((tmp_path / ".swigpylint" / "ed_i_lsp.py").resolve())
    assert (tmp_path / ".swigpylint" / ".gitignore").is_file()
    lines = data["text"].split("\n")
    assert lines[0].startswith("# type: ignore")
    k = next(i for i, ln in enumerate(lines) if ln.startswith("def f"))
    src_line, delta = data["linemap"][k]
    assert src.splitlines()[src_line - 1] == "    def f():" and delta == 4


def test_check_passes_python_to_ty(tmp_path: Path, monkeypatch):
    from swigpylint import check

    calls = []

    def fake_run(args, **kw):
        calls.append(args)
        return type("P", (), {"returncode": 0, "stdout": "[]", "stderr": ""})()

    monkeypatch.setattr(check, "run", fake_run)
    monkeypatch.setattr(check, "find_tool", lambda name: name)
    path = tmp_path / "py.i"
    path.write_text("%module py\n%pythoncode %{\nx = 1\n%}\n", encoding="utf-8")
    check.check_file(path, tmp_path, module=None, python="/venv/bin/python", use_ruff=False)
    assert calls and calls[0][0] == "ty" and calls[0][calls[0].index("--python") + 1] == "/venv/bin/python"


def test_pythonappend_val_is_any():
    src = "%pythonappend Foo::name %{\n    val = val.upper()\n%}\n"
    text = build_shadow(src, scan(src)).text
    assert "val: _swigpylint_Any = None" in text
