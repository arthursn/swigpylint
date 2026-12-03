"""``[tool.swigpylint]`` configuration from the nearest pyproject.toml.

Example::

    [tool.swigpylint]
    files = ["example.i"]              # default targets when no paths are given
    cpp = false                         # also clang-format C++ blocks
    sort_imports = true                 # sort Python imports (ruff's I rules) when formatting
    symbols = ["_example"]              # names only defined in SWIG's final output (typed as Any)

    [tool.swigpylint.modules]             # .i file -> SWIG-generated Python module
    "example.i" = "mypkg.example"
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib  # ty: ignore[import-not-found]


@dataclass
class Config:
    root: Path
    files: list[str] = field(default_factory=list)
    cpp: bool = False
    sort_imports: bool = True
    symbols: list[str] = field(default_factory=list)
    modules: dict[str, str] = field(default_factory=dict)

    def module_for(self, path: Path) -> str | None:
        try:
            rel = path.resolve().relative_to(self.root.resolve()).as_posix()
        except ValueError:
            rel = path.name
        return self.modules.get(rel)


def find_root(start: Path) -> Path:
    start = start.resolve()
    for d in [start, *start.parents] if start.is_dir() else start.parents:
        if (d / "pyproject.toml").is_file():
            return d
    return start if start.is_dir() else start.parent


def load_config(start: Path) -> Config:
    root = find_root(start)
    pyproject = root / "pyproject.toml"
    data: dict = {}
    if pyproject.is_file():
        with pyproject.open("rb") as fh:
            data = tomllib.load(fh).get("tool", {}).get("swigpylint", {})
    return Config(
        root=root,
        files=list(data.get("files", [])),
        cpp=bool(data.get("cpp", False)),
        sort_imports=bool(data.get("sort_imports", True)),
        symbols=[str(s) for s in data.get("symbols", [])],
        modules=dict(data.get("modules", {})),
    )
