"""Baseline functional and observability tests for Chaos Arena.

Immutable once frozen in M1: the SRE agent may run this suite via
`run_sandbox_tests` (`docker compose exec -T api pytest -q --tb=short`)
and may only add new files under `tests/regressions/test_incident_*.py`.
"""

from __future__ import annotations

import os
import time

import httpx
import pytest

from app.pricing import calculate_order_price

API_BASE_URL = os.getenv("CHAOS_API_URL", "http://127.0.0.1:8000").rstrip("/")


def test_pricing_unit_regular_and_bulk_discount() -> None:
    regular = calculate_order_price(unit_price_cents=2500, quantity=2)
    assert regular.subtotal_cents == 5000
    assert regular.discount_cents == 0
    assert regular.total_cents == 5000

    bulk = calculate_order_price(unit_price_cents=2500, quantity=5)
    assert bulk.subtotal_cents == 12500
    assert bulk.discount_cents == 1250
    assert bulk.total_cents == 11250


def test_pricing_unit_rejects_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        calculate_order_price(unit_price_cents=-1, quantity=1)
    with pytest.raises(ValueError):
        calculate_order_price(unit_price_cents=100, quantity=0)
    with pytest.raises(ValueError):
        calculate_order_price(unit_price_cents=100, quantity=1, discount_rate=1.5)


def test_health_and_readiness_probes() -> None:
    with httpx.Client(timeout=5.0) as client:
        r_health = client.get(f"{API_BASE_URL}/health")
        assert r_health.status_code == 200
        assert r_health.json()["status"] == "ok"

        r_ready = client.get(f"{API_BASE_URL}/ready")
        assert r_ready.status_code == 200, r_ready.text
        ready_body = r_ready.json()
        assert ready_body["status"] == "ready"
        assert ready_body["checks"]["database"]["status"] == "ok"
        assert ready_body["checks"]["worker"]["status"] == "ok"


def test_metrics_telemetry_contract() -> None:
    with httpx.Client(timeout=5.0) as client:
        resp = client.get(f"{API_BASE_URL}/metrics")
        assert resp.status_code == 200
        body = resp.json()
        assert "http" in body
        assert "database_pool" in body
        assert "orders" in body
        assert any(w["is_fresh"] for w in body["workers"])


def test_catalog_seeded_and_stock_validation() -> None:
    with httpx.Client(timeout=5.0) as client:
        prods = client.get(f"{API_BASE_URL}/api/v1/products")
        assert prods.status_code == 200
        items = prods.json()
        assert len(items) >= 5

        r_404 = client.get(f"{API_BASE_URL}/api/v1/products/999999")
        assert r_404.status_code == 404

        r_409 = client.post(
            f"{API_BASE_URL}/api/v1/orders",
            json={"product_id": items[0]["id"], "quantity": 999},
        )
        assert r_409.status_code == 409


def test_end_to_end_order_fulfillment_and_bulk_discount() -> None:
    with httpx.Client(timeout=5.0) as client:
        prod = client.get(f"{API_BASE_URL}/api/v1/products/1").json()
        if prod["stock"] < 10:
            client.post(f"{API_BASE_URL}/api/v1/products/1/restock", json={"delta": 50})
            prod = client.get(f"{API_BASE_URL}/api/v1/products/1").json()

        qty = 5
        expected_subtotal = prod["price_cents"] * qty
        expected_discount = round(expected_subtotal * 0.10)
        expected_total = expected_subtotal - expected_discount

        created = client.post(
            f"{API_BASE_URL}/api/v1/orders",
            json={"product_id": prod["id"], "quantity": qty},
        )
        assert created.status_code == 201, created.text
        order = created.json()
        assert order["discount_cents"] == expected_discount
        assert order["total_cents"] == expected_total

        after = client.get(f"{API_BASE_URL}/api/v1/products/{prod['id']}").json()
        assert after["stock"] == prod["stock"] - qty

        # Wait up to 8s for the background worker to fulfill the order
        deadline = time.monotonic() + 8.0
        final_order = order
        while time.monotonic() < deadline:
            final_order = client.get(f"{API_BASE_URL}/api/v1/orders/{order['id']}").json()
            if final_order["status"] in ("completed", "failed"):
                break
            time.sleep(0.3)

        assert final_order["status"] == "completed", f"Order not completed: {final_order}"
        assert final_order["processed_at"] is not None
