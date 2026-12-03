# swigpylint

Format and check the Python and C++ embedded in SWIG interface (`.i`) files with ruff, ty and clang-format.

Only SWIG's Python target is supported. Interfaces written for other target languages (Java, C#, …) are out of scope.

Install it as a global tool from GitHub:

```sh
uv tool install git+https://github.com/arthursn/swigpylint
```

Or add it to a project's dev dependencies, so the VS Code extension finds it in `.venv`:

```sh
uv add --dev git+https://github.com/arthursn/swigpylint
```

Then, from a project containing `.i` files:

```sh
swigpylint check                 # ruff + ty on %pythoncode/%pythonbegin blocks
swigpylint format [--check|--diff] [--cpp] [--no-sort-imports]
swigpylint shadow example.i --map       # see what ty/ruff actually look at
```

How it works:

- **check** writes a shadow module, `.swigpylint/<name>_i.py`. It contains:
  - the `%pythonbegin` code;
  - `from <generated module> import *`;
  - every `%extend X { %pythoncode %{...%} }` block, wrapped in `class _stub(X):` so `self`, `super()` and `Self` resolve.
  It runs ruff/ty on that module and maps each diagnostic back to its `.i` line and column. Ruff rules are reported as warnings, except syntax errors and `F821` (undefined name), which are errors, as in the ruff VS Code extension. Any ruff violation still makes `check` exit 1. Type checking needs the SWIG module to be built (`mypkg/example.py`).

  Undefined names: map each `.i` file to its generated module in `[tool.swigpylint.modules]` so its names are star-imported. List anything that still only exists in SWIG's final output (e.g. underscore names such as `_example`, which `import *` skips) in `symbols`; each is declared as `Any` in the shadow module.
- **format** sorts the imports of each Python block (`ruff check --select I --fix`, using your isort settings; turn off with `--no-sort-imports` or `sort_imports = false`), then runs `ruff format` on it and puts the result back at the block's original indent, using the project's ruff settings. `--cpp` (or `cpp = true`) also runs clang-format on `%{ %}`, `%inline`, `%typemap` and `%exception` bodies. `$1`/`$result`/`$action` are protected first. clang-format sorts `#include`s unless your `.clang-format` sets `SortIncludes: Never`.

A complete, buildable project is in [`example/`](example/README.md).

Configuration goes in `pyproject.toml`:

```toml
[tool.swigpylint]
files = ["example.i"]
cpp = false
sort_imports = true
symbols = ["_example"]   # names that only exist in SWIG's final output
[tool.swigpylint.modules]
"example.i" = "mypkg.example"
```

## VS Code

`vscode/` holds a dependency-free extension: highlighting, diagnostics, quick fixes, formatting, Pylance features in Python blocks, and the interpreter in the status bar. Its features, settings and known issues are documented in [`vscode/README.md`](vscode/README.md), which also appears on the extension's Details page in VS Code.

```sh
cd vscode && npx @vscode/vsce package --allow-missing-repository --skip-license
code --install-extension swigpylint-0.1.0.vsix
```

By default it runs the workspace's `.venv/bin/swigpylint` if present, otherwise `swigpylint` on PATH; override this with `swigpylint.command`.

## Development

```sh
uv run pytest
uv tool install -e .   # use this checkout as the global swigpylint; edits apply immediately
```
