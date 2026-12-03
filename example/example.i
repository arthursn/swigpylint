// Example SWIG interface for swigpylint. The C++ library is include/shapes.h.
// Generated Python module: mypkg/example.py (+ the extension module mypkg/_example).
%module(package="mypkg") example

%pythonbegin %{
from typing import Self

from . import _helpers
%}

%{
#include "shapes.h"
%}

%include <std_string.i>
%include <std_vector.i>

%template(DoubleVector) std::vector<double>;

// Turn C++ exceptions into Python exceptions. Formatted by clang-format (cpp = true); $action is preserved.
%exception {
    try {
        $action
    } catch (const std::invalid_argument& e) {
        SWIG_exception(SWIG_ValueError, e.what());
    } catch (const std::exception& e) {
        SWIG_exception(SWIG_RuntimeError, e.what());
    }
}

// Python code run after the wrapped method; `val` is its return value.
%pythonappend geo::Shape::name %{
    val = val.capitalize()
%}

%include "shapes.h"

// Methods added to the generated proxy classes: `self` resolves to the wrapped class.
%extend geo::Shape {
%pythoncode %{
    def describe(self) -> str:
        return f"{self.name()} with area {self.area():.3f}"

    def scaled_area(self, factor: float) -> float:
        _helpers.check_non_negative("factor", factor)
        return self.area() * factor**2
%}
}

%extend geo::Rectangle {
%pythoncode %{
    @classmethod
    def square(cls, side: float) -> Self:
        return cls(side, side)
%}
}

// Module-level helpers: Shape, Circle and total_area come from the generated module.
%pythoncode %{
def largest(shapes: list[Shape]) -> Shape:
    """Return the shape with the largest area."""
    return max(shapes, key=lambda s: s.area())


def sum_areas(shapes: list[Shape]) -> float:
    return total_area(DoubleVector([s.area() for s in shapes]))


def unit_circle() -> Circle:
    return Circle(1.0)
%}
