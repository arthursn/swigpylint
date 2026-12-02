#pragma once

#include <cmath>
#include <stdexcept>
#include <string>
#include <vector>

namespace geo {

class Shape {
public:
    virtual ~Shape() = default;
    virtual double area() const = 0;
    virtual std::string name() const = 0;
};

class Circle : public Shape {
public:
    explicit Circle(double radius) : radius_(radius) {
        if (radius < 0) throw std::invalid_argument("radius must be non-negative");
    }
    double radius() const { return radius_; }
    double area() const override { return M_PI * radius_ * radius_; }
    std::string name() const override { return "circle"; }

private:
    double radius_;
};

class Rectangle : public Shape {
public:
    Rectangle(double width, double height) : width_(width), height_(height) {}
    double width() const { return width_; }
    double height() const { return height_; }
    double area() const override { return width_ * height_; }
    std::string name() const override { return "rectangle"; }

private:
    double width_;
    double height_;
};

inline double total_area(const std::vector<double>& areas) {
    double sum = 0;
    for (double a : areas) sum += a;
    return sum;
}

}  // namespace geo
