"""Plain Python helpers used from the interface file."""


def check_non_negative(name: str, value: float) -> None:
    if value < 0:
        msg = f"{name} must be non-negative, got {value}"
        raise ValueError(msg)
