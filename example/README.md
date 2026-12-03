# swigpylint example

A small SWIG project to try swigpylint and the VS Code extension on. `include/shapes.h` is the C++ library. `example.i` wraps it and adds Python code with `%pythonbegin`, `%pythonappend`, `%extend … %pythoncode` and module-level `%pythoncode`. The result is the `mypkg` package.

You need SWIG 4 and a C++ compiler.

```sh
cd example
uv sync                 # builds mypkg/_example and mypkg/example.py in place, installs swigpylint from ..
uv run python -c "import mypkg; print(mypkg.Circle(2).describe())"

uv run swigpylint check    # ruff + ty on the embedded Python (clean)
uv run swigpylint format --diff
uv run swigpylint shadow example.i --map
```

Configuration lives in `pyproject.toml` (`[tool.swigpylint]`, `[tool.ruff]`) and `.clang-format`. `uv sync` rebuilds the extension when `example.i`, `include/shapes.h` or `setup.py` change. After changing the interface, run it again, so ty and Pylance see the new generated module.
