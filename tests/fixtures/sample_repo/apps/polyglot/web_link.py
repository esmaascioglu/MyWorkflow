"""Names that exist only on the TypeScript side: the Python resolver must never link them."""

from src.money import formatPrice


def show_price(value):
    """Format a price with the web helper."""
    return formatPrice(value)
