"""Example package wrapping include/shapes.h with SWIG."""

from .example import Circle, Rectangle, Shape, largest, sum_areas, unit_circle

__all__ = ["Circle", "Rectangle", "Shape", "largest", "sum_areas", "unit_circle"]
