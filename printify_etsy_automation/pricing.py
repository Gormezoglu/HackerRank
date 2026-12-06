"""Exact dollar -> integer-cent conversion shared by the CLI and the web app."""

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation


def dollars_to_cents(amount) -> int:
    """Convert a dollar amount (str, int, float or Decimal) to integer cents.

    The conversion goes through ``Decimal(str(amount))`` so that 19.99 is
    exactly 1999 cents (``int(19.99 * 100)`` is 1998). Fractions of a cent
    are rounded half up.

    Raises:
        ValueError: if the amount is not a number, is NaN/infinite, is
            negative, or is too large to be expressed in cents.
    """
    if isinstance(amount, bool):
        raise ValueError(f"Invalid price {amount!r}: not a number.")
    try:
        value = Decimal(str(amount).strip())
    except (InvalidOperation, ValueError):
        raise ValueError(f"Invalid price {amount!r}: not a number.") from None
    if not value.is_finite():
        raise ValueError(f"Invalid price {amount!r}: must be a finite number.")
    if value < 0:
        raise ValueError(f"Invalid price {amount!r}: must not be negative.")
    try:
        cents = (value * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    except InvalidOperation:
        raise ValueError(f"Invalid price {amount!r}: amount is too large.") from None
    return int(cents)
