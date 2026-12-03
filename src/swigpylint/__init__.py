"""Tooling for code embedded in SWIG interface (.i) files."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("swigpylint")  # set by hatch-vcs from the git tag at install time
except PackageNotFoundError:  # running from a source tree that isn't installed
    __version__ = "0+unknown"
