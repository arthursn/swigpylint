"""swigpylint command line interface."""

from __future__ import annotations

import argparse
import difflib
import json
import sys
from pathlib import Path

from . import __version__
from .check import check_file, ensure_shadow_dir, shadow_path
from .config import Config, load_config
from .extract import SwigScanError, scan
from .fmt import format_source
from .shadow import build_shadow
from .tools import ToolError


def _targets(paths: list[str], cfg: Config) -> list[Path]:
    if paths:
        return [Path(p) for p in paths]
    if not cfg.files:
        sys.exit("swigpylint: no files given and no [tool.swigpylint] files configured")
    return [cfg.root / f for f in cfg.files]


def _display(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(Path.cwd().resolve()))
    except ValueError:
        return str(path)


def cmd_format(args: argparse.Namespace) -> int:
    if args.stdin_filename:
        path = Path(args.stdin_filename)
        cfg = load_config(path)
        src = sys.stdin.read()
        res = format_source(
            src,
            path.resolve(),
            cpp=cfg.cpp if args.cpp is None else args.cpp,
            sort_imports=cfg.sort_imports if args.sort_imports is None else args.sort_imports,
        )
        sys.stdout.write(res.text)
        for line, msg in res.errors:
            print(f"{args.stdin_filename}:{line}: {msg}", file=sys.stderr)
        return 0 if res.ok else 2

    status = 0
    cwd_cfg = load_config(Path.cwd())
    for path in _targets(args.paths, cwd_cfg):
        cfg = load_config(path)
        src = path.read_text(encoding="utf-8")
        res = format_source(
            src,
            path.resolve(),
            cpp=cfg.cpp if args.cpp is None else args.cpp,
            sort_imports=cfg.sort_imports if args.sort_imports is None else args.sort_imports,
        )
        name = _display(path)
        for line, msg in res.errors:
            print(f"{name}:{line}: {msg}", file=sys.stderr)
            status = 2
        if res.text == src:
            continue
        if args.diff:
            sys.stdout.writelines(difflib.unified_diff(src.splitlines(True), res.text.splitlines(True), f"a/{name}", f"b/{name}"))
        if args.check or args.diff:
            print(f"would reformat {name}", file=sys.stderr)
            status = max(status, 1)
        else:
            path.write_text(res.text, encoding="utf-8")
            print(f"reformatted {name}", file=sys.stderr)
    return status


def cmd_check(args: argparse.Namespace) -> int:
    all_diags = []
    cwd_cfg = load_config(Path.cwd())
    for path in _targets(args.paths, cwd_cfg):
        cfg = load_config(path)
        all_diags += check_file(
            path,
            cfg.root,
            module=args.module or cfg.module_for(path),
            symbols=cfg.symbols,
            python=args.python,
            display=_display(path),
            use_ruff=not args.no_ruff,
            use_ty=not args.no_ty,
        )
    if args.output_format == "json":
        json.dump([d.to_dict() for d in all_diags], sys.stdout, indent=2)
        sys.stdout.write("\n")
    else:
        for d in all_diags:
            print(d)
        if all_diags:
            print(f"Found {len(all_diags)} diagnostic(s).", file=sys.stderr)
    # Any ruff violation fails (like `ruff check`); ty warnings don't (like `ty check`).
    return 1 if any(d.severity == "error" or d.source == "ruff" for d in all_diags) else 0


def cmd_shadow(args: argparse.Namespace) -> int:
    if not (args.path or args.stdin_filename):
        sys.exit("swigpylint shadow: give a path or --stdin-filename")
    path = Path(args.stdin_filename or args.path)
    cfg = load_config(path)
    src = sys.stdin.read() if args.stdin_filename else path.read_text(encoding="utf-8")
    shadow = build_shadow(src, scan(src), module=args.module or cfg.module_for(path), source_name=path.name, symbols=cfg.symbols)
    info: dict = {"text": "", "linemap": shadow.linemap, "rewritten": sorted(shadow.rewritten)}
    if args.editor:
        # Pylance only provides features for this copy: keep its diagnostics out of the Problems panel.
        shadow.lines[0] = "# type: ignore  " + shadow.lines[0]
        ensure_shadow_dir(cfg.root)
        info["path"] = str(shadow_path(path, cfg.root, "_i_lsp").resolve())
    info["text"] = shadow.text
    if args.output:
        out = Path(args.output)
        out.parent.mkdir(parents=True, exist_ok=True)
        if (out.read_text(encoding="utf-8") if out.is_file() else None) != shadow.text:
            out.write_text(shadow.text, encoding="utf-8")
    if args.output_format == "json":
        json.dump(info, sys.stdout)
        sys.stdout.write("\n")
    elif args.map:
        for k, (line, origin) in enumerate(zip(shadow.lines, shadow.linemap), 1):
            where = f"{origin[0]:>5}" if origin else "    -"
            print(f"{k:>5} <- {where} | {line}")
    elif not args.output:
        sys.stdout.write(shadow.text)
    return 0


def cmd_blocks(args: argparse.Namespace) -> int:
    src = Path(args.path).read_text(encoding="utf-8")
    for b in scan(src):
        ctx = f" in %extend {b.extend_name}" if b.extend_name else ""
        print(f"{b.line:>5}  {b.lang:<6} {b.context:<8} %{b.directive}{ctx}{' (macro)' if b.in_macro else ''}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="swigpylint", description="Format and check code embedded in SWIG interface files.")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    f = sub.add_parser("format", help="format embedded Python (ruff) and optionally C++ (clang-format)")
    f.add_argument("paths", nargs="*")
    f.add_argument("--check", action="store_true", help="exit 1 if any file would be reformatted")
    f.add_argument("--diff", action="store_true", help="print a diff instead of writing")
    f.add_argument("--cpp", dest="cpp", action="store_true", default=None, help="also format C++ blocks")
    f.add_argument("--no-cpp", dest="cpp", action="store_false")
    f.add_argument("--sort-imports", dest="sort_imports", action="store_true", default=None, help="sort Python imports (default)")
    f.add_argument("--no-sort-imports", dest="sort_imports", action="store_false")
    f.add_argument("--stdin-filename", help="read source from stdin, write result to stdout")
    f.set_defaults(func=cmd_format)

    c = sub.add_parser("check", help="lint (ruff) and type-check (ty) embedded Python")
    c.add_argument("paths", nargs="*")
    c.add_argument("--output-format", choices=["text", "json"], default="text")
    c.add_argument("--module", help="SWIG-generated Python module to star-import (overrides config)")
    c.add_argument("--no-ruff", action="store_true")
    c.add_argument("--no-ty", action="store_true")
    c.add_argument("--python", help="Python interpreter or environment ty should use")
    c.set_defaults(func=cmd_check)

    s = sub.add_parser("shadow", help="print the generated shadow Python module")
    s.add_argument("path", nargs="?")
    s.add_argument("--module")
    s.add_argument("--stdin-filename", help="read the .i source from stdin; config is resolved from this path")
    s.add_argument("--output", help="write the shadow module to this file")
    s.add_argument("--output-format", choices=["text", "json"], default="text", help="json: {text, linemap, rewritten[, path]}")
    s.add_argument(
        "--editor",
        action="store_true",
        help="copy for Pylance: mark it `# type: ignore` and report its path (.swigpylint/<name>_i_lsp.py) in json",
    )
    s.add_argument("--map", action="store_true", help="show the shadow -> .i line mapping")
    s.set_defaults(func=cmd_shadow)

    b = sub.add_parser("blocks", help="list the embedded code blocks found")
    b.add_argument("path")
    b.set_defaults(func=cmd_blocks)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (ToolError, SwigScanError, OSError, ValueError) as exc:
        print(f"swigpylint: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
