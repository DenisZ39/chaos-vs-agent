"""Post-mortem regression test for inc-01-pricing-bug."""

from app.pricing import calculate_order_price


def test_incident_01_bulk_discount_subtracts_not_adds() -> None:
    breakdown = calculate_order_price(unit_price_cents=4000, quantity=6)
    assert breakdown.subtotal_cents == 24000
    assert breakdown.discount_cents == 2400
    assert breakdown.total_cents == 21600
    assert breakdown.total_cents < breakdown.subtotal_cents
