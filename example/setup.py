"""The SWIG extension. setuptools can only declare extension modules here, not in pyproject.toml."""

from setuptools import Extension, setup

setup(
    ext_modules=[
        Extension(
            "mypkg._example",
            sources=["example.i"],
            include_dirs=["include"],
            swig_opts=["-c++", "-Iinclude", "-outdir", "mypkg"],
            extra_compile_args=["-std=c++17"],
        )
    ],
)
