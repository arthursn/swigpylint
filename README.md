# swigfmt

Format and check the Python and C++ embedded in SWIG interface (`.i`) files with ruff, ty and clang-format.

Install it once as a global tool (editable, so changes here apply immediately):

```sh
uv tool install -e ~/repositories/swigfmt
```

Then, from a project containing `.i` files:

```sh
swigfmt check                 # ruff + ty on %pythoncode/%pythonbegin blocks
swigfmt format [--check|--diff] [--cpp] [--no-sort-imports]
swigfmt shadow example.i --map       # see what ty/ruff actually look at
```

How it works:

- **check** writes a shadow module, `.swigfmt/<name>_i.py`. It contains:
  - the `%pythonbegin` code;
  - `from <generated module> import *`;
  - every `%extend X { %pythoncode %{...%} }` block, wrapped in `class _stub(X):` so `self`, `super()` and `Self` resolve.
  It runs ruff/ty on that module and maps each diagnostic back to its `.i` line and column. Ruff rules are reported as warnings, except syntax errors and `F821` (undefined name), which are errors, as in the ruff VS Code extension. Any ruff violation still makes `check` exit 1. Type checking needs the SWIG module to be built (`mypkg/example.py`).

  Undefined names: map each `.i` file to its generated module in `[tool.swigfmt.modules]` so its names are star-imported. List anything that still only exists in SWIG's final output (e.g. underscore names such as `_example`, which `import *` skips) in `symbols`; each is declared as `Any` in the shadow module.
- **format** sorts the imports of each Python block (`ruff check --select I --fix`, using your isort settings; turn off with `--no-sort-imports` or `sort_imports = false`), then runs `ruff format` on it and puts the result back at the block's original indent, using the project's ruff settings. `--cpp` (or `cpp = true`) also runs clang-format on `%{ %}`, `%inline`, `%typemap` and `%exception` bodies. `$1`/`$result`/`$action` are protected first. clang-format sorts `#include`s unless your `.clang-format` sets `SortIncludes: Never`.

Configuration goes in `pyproject.toml`:

```toml
[tool.swigfmt]
files = ["example.i"]
cpp = false
sort_imports = true
symbols = ["_example"]   # names that only exist in SWIG's final output
[tool.swigfmt.modules]
"example.i" = "mypkg.example"
```

## VS Code

`vscode/` holds a dependency-free extension. It provides:

- the `swig` language, with Python and C++ highlighting inside the embedded blocks and `$var` highlighting;
- diagnostics on open and save;
- ruff quick fixes (mapped back from the shadow module) and "Disable for this line" (`# noqa: CODE`). They are offered only while the buffer matches the last check, so save to refresh them;
- Format Document;
- Pylance features in Python blocks: go to definition (Ctrl+click), hover and semantic highlighting. The extension keeps a copy of the shadow module, `.swigfmt/<name>_i_lsp.py`, in sync with the buffer, asks Pylance about it and maps the answers back. Turn this off with `swigfmt.languageFeatures`;
- the active Python interpreter next to the language indicator, e.g. `SWIG (Python 3.14.6)`. It comes from the Python extension, and is also passed to ty (`swigfmt check --python`), so ty and Pylance see the same environment. Click it to change the interpreter.

```sh
cd vscode && npx @vscode/vsce package --allow-missing-repository --skip-license
code --install-extension swigfmt-0.1.0.vsix
```

By default it runs the workspace's `.venv/bin/swigfmt` if present, otherwise `swigfmt` on PATH; override this with `swigfmt.command`. The embedded regions get highlighting, comment toggling and brackets. Completion, rename and references aren't forwarded yet, and C++ blocks get no IntelliSense. `SWIG: Show Shadow Python Module` opens the shadow module, which gets all of Pylance.

## Development

```sh
uv run pytest
```
