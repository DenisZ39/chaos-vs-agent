"""Pure business logic for order pricing and bulk discounts.

Keeping pricing logic isolated in its own module makes it easy to unit-test
and cleanly separates domain calculations from HTTP and database concerns.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class PriceBreakdown:
    """Deterministic integer-cent breakdown for an order."""

    unit_price_cents: int
    subtotal_cents: int
    discount_cents: int
    total_cents: int


def calculate_order_price(
    unit_price_cents: int,
    quantity: int,
    bulk_threshold: int = 5,
    discount_rate: float = 0.10,
) -> PriceBreakdown:
    """Compute order total in integer cents with optional bulk discount."""
    if unit_price_cents < 0:
        raise ValueError("unit_price_cents must be non-negative")
    if quantity <= 0:
        raise ValueError("quantity must be positive")
    if not (0.0 <= discount_rate <= 1.0):
        raise ValueError("discount_rate must be between 0.0 and 1.0")

    subtotal_cents = unit_price_cents * quantity
    discount_cents = round(subtotal_cents * discount_rate) if quantity >= bulk_threshold else 0
    total_cents = subtotal_cents - discount_cents

    return PriceBreakdown(
        unit_price_cents=unit_price_cents,
        subtotal_cents=subtotal_cents,
        discount_cents=discount_cents,
        total_cents=total_cents,
    )
