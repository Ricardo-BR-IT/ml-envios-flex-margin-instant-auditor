import pytest
import decimal
from handler import execute_action, handle_webhook

SAMPLE_PAYLOAD = {
    "sale_price": 150.0,
    "product_cost": 45.0,
    "shipping_cost": 12.5,
    "tax_regime": "Simples Nacional",
    "tax_rate_percent": 6.0,
    "ml_fee_tier": "Premium",
    "ml_fee_percent": 19.0,
}

TENANT_CTX = {"access_token": None}


def test_calculate_net_margin_instant_default():
    result = execute_action("calculate_net_margin_instant", SAMPLE_PAYLOAD, TENANT_CTX)
    assert result["action"] == "calculate_net_margin_instant"
    assert "timestamp" in result
    breakdown = result["breakdown"]
    assert breakdown["sale_price"] == 150.0
    assert breakdown["product_cost"] == 45.0
    assert breakdown["shipping_cost"] == 12.5
    assert breakdown["ml_fee"] == 28.5
    assert breakdown["tax"] == 9.0
    expected_net = 150.0 - 28.5 - 9.0 - 12.5 - 45.0
    assert breakdown["net_margin"] == expected_net


def test_simulate_freight_and_whatsapp_report():
    edge_payload = {
        "sale_price": 1000.0,
        "product_cost": 600.0,
        "shipping_cost": 50.0,
        "tax_regime": "Lucro Presumido",
        "tax_rate_percent": 15.0,
        "ml_fee_tier": "Classic",
        "ml_fee_percent": 0.0,
    }
    impact_result = execute_action("simulate_freight_deduction_impact", edge_payload, TENANT_CTX)
    assert impact_result["action"] == "simulate_freight_deduction_impact"
    impact = impact_result["impact"]
    assert "with_freight" in impact
    assert "without_freight" in impact
    assert "difference" in impact
    assert impact["difference"] == -50.0

    report_result = execute_action("generate_whatsapp_margin_report", edge_payload, TENANT_CTX)
    assert report_result["action"] == "generate_whatsapp_margin_report"
    assert "report" in report_result
    assert "🟢 Net Margin" in report_result["report"]
    assert "⚡️ Freight Impact" in report_result["report"]
    assert "breakdown" in report_result
    assert "impact" in report_result


def test_handle_webhook_orders_paid():
    webhook_payload = {
        "sale_price": 200.0,
        "product_cost": 80.0,
        "shipping_cost": 15.0,
        "tax_regime": "Simples Nacional",
        "tax_rate_percent": 4.0,
        "ml_fee_tier": "Premium",
        "ml_fee_percent": 19.0,
    }
    result = handle_webhook("orders/paid", webhook_payload, TENANT_CTX)
    assert result["handled"] is True
    assert result["event_type"] == "orders/paid"
    assert result["action_result"] is not None
    assert result["action_result"]["action"] == "calculate_net_margin_instant"
    assert "breakdown" in result["action_result"]
    assert "timestamp" in result


def test_boundary_and_invalid_values():
    zero_payload = {
        "sale_price": 0.0,
        "product_cost": 0.0,
        "shipping_cost": 0.0,
        "tax_regime": "Simples Nacional",
        "tax_rate_percent": 0.0,
        "ml_fee_tier": "Premium",
        "ml_fee_percent": 0.0,
    }
    result = execute_action("calculate_net_margin_instant", zero_payload, TENANT_CTX)
    assert result["breakdown"]["net_margin"] == 0.0

    missing_payload = {
        "sale_price": 100.0,
        "product_cost": 30.0,
    }
    with pytest.raises(ValueError, match="Missing required payload fields"):
        execute_action("calculate_net_margin_instant", missing_payload, TENANT_CTX)

    invalid_action_payload = dict(SAMPLE_PAYLOAD)
    with pytest.raises(ValueError, match="Unsupported action"):
        execute_action("invalid_action", invalid_action_payload, TENANT_CTX)

    webhook_unknown = handle_webhook("unknown/event", SAMPLE_PAYLOAD, TENANT_CTX)
    assert webhook_unknown["handled"] is False
    assert webhook_unknown["action_result"] is None

    webhook_payment_failed = handle_webhook("invoice.payment_failed", {"order_id": "123"}, TENANT_CTX)
    assert webhook_payment_failed["handled"] is True
    assert webhook_payment_failed["action_result"]["status"] == "payment_failed"