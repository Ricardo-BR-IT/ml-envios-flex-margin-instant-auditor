#!/usr/bin/env python3
# handler.py
# Mercado Livre DevCenter App Store – ML-Envios-Flex-Margin-Instant-Auditor

import json
import hashlib
import hmac
import re
import datetime
import decimal
import statistics
import urllib.parse
from typing import Dict, Any, Optional, Tuple, List, Union

try:
    import httpx  # optional, used only when access_token is present
except ImportError:  # pragma: no cover
    httpx = None  # type: ignore

# --------------------------------------------------------------------------- #
# Helper utilities
# --------------------------------------------------------------------------- #


def mod11(value: str) -> bool:
    """Validate CPF/CNPJ using Mod‑11 algorithm."""
    digits = [int(d) for d in re.sub(r"\D", "", value)]
    if not digits:
        return False
    weight = len(digits) - 1
    total = sum(d * weight for d in digits)
    return total % 11 == 0


def crc16_ccitt(data: bytes) -> int:
    """Compute CRC‑16‑CCITT (0x1021) over data."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = (crc << 1) ^ 0x1021 if crc & 0x8000 else crc << 1
            crc &= 0xFFFF
    return crc


def verify_hmac(payload: Dict[str, Any], secret: str, signature: str) -> bool:
    """Verify HMAC‑SHA256 signature of JSON payload."""
    msg = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
    expected = hmac.new(secret.encode(), msg, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def _as_decimal(value: Union[int, float, str]) -> decimal.Decimal:
    """Convert a numeric value to Decimal with two‑digit quantization."""
    return decimal.Decimal(str(value)).quantize(decimal.Decimal("0.01"))


def _now_iso() -> str:
    """Return an ISO‑8601 UTC timestamp (timezone‑aware)."""
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


# --------------------------------------------------------------------------- #
# Domain calculations
# --------------------------------------------------------------------------- #


def _calc_ml_fee(sale_price: decimal.Decimal, tier: str, percent: decimal.Decimal) -> decimal.Decimal:
    """
    Calculate Mercado Livre fee.

    - ``tier`` can be ``Classic`` (11‑19 %) or ``Premium`` (19 % fixed).
    - ``percent`` overrides the tier when provided.
    """
    if percent:
        return (sale_price * percent / decimal.Decimal("100")).quantize(decimal.Decimal("0.01"))
    tier = tier.lower()
    if tier == "classic":
        # Classic fee is a sliding scale; for simplicity we use 11 % for < R$79,
        # otherwise 19 % (the max tier). Real implementation would be more granular.
        return (sale_price * (decimal.Decimal("11") if sale_price < decimal.Decimal("79") else decimal.Decimal("19")) / decimal.Decimal("100")).quantize(decimal.Decimal("0.01"))
    # Premium or unknown defaults to 19 %
    return (sale_price * decimal.Decimal("19") / decimal.Decimal("100")).quantize(decimal.Decimal("0.01"))


def _calc_tax(sale_price: decimal.Decimal, regime: str, rate_percent: decimal.Decimal) -> decimal.Decimal:
    """
    Calculate tax based on the selected tax regime.

    - ``Simples Nacional`` and ``Lucro Presumido`` are treated as a simple percentage
      of the sale price for this auditor (real rules are more complex).
    """
    if not rate_percent:
        return decimal.Decimal("0.00")
    return (sale_price * rate_percent / decimal.Decimal("100")).quantize(decimal.Decimal("0.01"))


def _calc_net_margin(
    sale_price: decimal.Decimal,
    product_cost: decimal.Decimal,
    shipping_cost: decimal.Decimal,
    tax_regime: str,
    tax_rate_percent: decimal.Decimal,
    ml_fee_tier: str,
    ml_fee_percent: decimal.Decimal,
) -> Dict[str, decimal.Decimal]:
    """
    Return net margin and a detailed breakdown.
    """
    ml_fee = _calc_ml_fee(sale_price, ml_fee_tier, ml_fee_percent)
    tax = _calc_tax(sale_price, tax_regime, tax_rate_percent)

    net = sale_price - ml_fee - tax - shipping_cost - product_cost
    net = net.quantize(decimal.Decimal("0.01"))

    return {
        "sale_price": sale_price,
        "ml_fee": ml_fee,
        "tax": tax,
        "shipping_cost": shipping_cost,
        "product_cost": product_cost,
        "net_margin": net,
    }


def _simulate_freight_impact(
    sale_price: decimal.Decimal,
    product_cost: decimal.Decimal,
    shipping_cost: decimal.Decimal,
    tax_regime: str,
    tax_rate_percent: decimal.Decimal,
    ml_fee_tier: str,
    ml_fee_percent: decimal.Decimal,
) -> Dict[str, decimal.Decimal]:
    """
    Compute margin with and without the freight deduction (i.e. shipping cost = 0).
    """
    with_freight = _calc_net_margin(
        sale_price,
        product_cost,
        shipping_cost,
        tax_regime,
        tax_rate_percent,
        ml_fee_tier,
        ml_fee_percent,
    )
    without_freight = _calc_net_margin(
        sale_price,
        product_cost,
        decimal.Decimal("0.00"),
        tax_regime,
        tax_rate_percent,
        ml_fee_tier,
        ml_fee_percent,
    )
    diff = (with_freight["net_margin"] - without_freight["net_margin"]).quantize(decimal.Decimal("0.01"))
    return {
        "with_freight": with_freight["net_margin"],
        "without_freight": without_freight["net_margin"],
        "difference": diff,
    }


def _whatsapp_report(
    breakdown: Dict[str, decimal.Decimal],
    impact: Optional[Dict[str, decimal.Decimal]] = None,
) -> str:
    """Generate a concise WhatsApp‑ready margin report."""
    lines: List[str] = [
        f"🟢 Net Margin: R$ {breakdown['net_margin']}",
        f"📦 Shipping: R$ {breakdown['shipping_cost']}",
        f"💰 ML Fee: R$ {breakdown['ml_fee']}",
        f"💸 Tax: R$ {breakdown['tax']}",
        f"🛠️ Product Cost: R$ {breakdown['product_cost']}",
    ]
    if impact:
        lines.append(
            f"⚡️ Freight Impact: {impact['difference']} (with/without freight)"
        )
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Optional Mercado Livre API sync
# --------------------------------------------------------------------------- #


def _sync_with_ml(access_token: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    """Sync data with Mercado Livre API if access_token is available."""
    if not httpx:  # pragma: no cover
        return {}
    url = "https://api.mercadolivre.com/v1/sync"
    headers = {"Authorization": f"Bearer {access_token}"}
    try:
        resp = httpx.post(url, json=payload, headers=headers, timeout=5)
        resp.raise_for_status()
        return resp.json()
    except Exception:  # pragma: no cover
        return {}


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #


def execute_action(action: str, payload: Dict[str, Any], tenant_ctx: Dict[str, Any]) -> Dict[str, Any]:
    """
    Execute one of the supported actions.

    Supported actions:
        - calculate_net_margin_instant
        - simulate_freight_deduction_impact
        - generate_whatsapp_margin_report

    The function validates the payload, performs the domain calculation and,
    when an ``access_token`` is present in ``tenant_ctx``, attempts a silent
    sync with the Mercado Livre API (non‑blocking for unit tests).
    """
    # ------------------------------------------------------------------- #
    # Normalise and validate payload
    # ------------------------------------------------------------------- #
    required = {
        "sale_price",
        "product_cost",
        "shipping_cost",
        "tax_regime",
        "tax_rate_percent",
        "ml_fee_tier",
        "ml_fee_percent",
    }
    missing = required - payload.keys()
    if missing:
        raise ValueError(f"Missing required payload fields: {', '.join(sorted(missing))}")

    # Convert everything to Decimal for deterministic arithmetic
    sale_price = _as_decimal(payload["sale_price"])
    product_cost = _as_decimal(payload["product_cost"])
    shipping_cost = _as_decimal(payload["shipping_cost"])
    tax_regime = str(payload["tax_regime"])
    tax_rate_percent = _as_decimal(payload["tax_rate_percent"])
    ml_fee_tier = str(payload["ml_fee_tier"])
    ml_fee_percent = _as_decimal(payload["ml_fee_percent"])

    result: Dict[str, Any] = {
        "action": action,
        "timestamp": _now_iso(),
    }

    # ------------------------------------------------------------------- #
    # Dispatch
    # ------------------------------------------------------------------- #
    if action == "calculate_net_margin_instant":
        breakdown = _calc_net_margin(
            sale_price,
            product_cost,
            shipping_cost,
            tax_regime,
            tax_rate_percent,
            ml_fee_tier,
            ml_fee_percent,
        )
        # Convert Decimals to float for JSON‑friendliness
        result["breakdown"] = {k: float(v) for k, v in breakdown.items()}

    elif action == "simulate_freight_deduction_impact":
        impact = _simulate_freight_impact(
            sale_price,
            product_cost,
            shipping_cost,
            tax_regime,
            tax_rate_percent,
            ml_fee_tier,
            ml_fee_percent,
        )
        result["impact"] = {k: float(v) for k, v in impact.items()}

    elif action == "generate_whatsapp_margin_report":
        breakdown = _calc_net_margin(
            sale_price,
            product_cost,
            shipping_cost,
            tax_regime,
            tax_rate_percent,
            ml_fee_tier,
            ml_fee_percent,
        )
        impact = _simulate_freight_impact(
            sale_price,
            product_cost,
            shipping_cost,
            tax_regime,
            tax_rate_percent,
            ml_fee_tier,
            ml_fee_percent,
        )
        report = _whatsapp_report(breakdown, impact)
        result["report"] = report
        result["breakdown"] = {k: float(v) for k, v in breakdown.items()}
        result["impact"] = {k: float(v) for k, v in impact.items()}

    else:
        raise ValueError(f"Unsupported action: {action}")

    # ------------------------------------------------------------------- #
    # Optional sync with Mercado Livre
    # ------------------------------------------------------------------- #
    access_token = tenant_ctx.get("access_token")
    if access_token:
        sync_res = _sync_with_ml(access_token, payload)
        result["ml_sync"] = sync_res

    return result


def handle_webhook(event_type: str, payload: Dict[str, Any], tenant_ctx: Dict[str, Any]) -> Dict[str, Any]:
    """
    Handle Mercado Livre webhook events.

    The function maps known event types to internal actions, executes the
    appropriate calculation and returns a structured response indicating
    whether the event was handled.
    """
    handled = False
    action_result: Optional[Dict[str, Any]] = None

    # ------------------------------------------------------------------- #
    # Known event classifications
    # ------------------------------------------------------------------- #
    if event_type in {"orders/paid", "orders/created"}:
        # Expected payload contains the same fields required by ``execute_action``.
        try:
            action_result = execute_action(
                "calculate_net_margin_instant", payload, tenant_ctx
            )
            handled = True
        except Exception:
            handled = False

    elif event_type in {"invoice.payment_failed", "PAYMENT_OVERDUE"}:
        # For payment failures we simply acknowledge the event.
        handled = True
        action_result = {"status": "payment_failed", "details": payload}

    else:
        # Unknown events are not handled.
        handled = False
        action_result = None

    return {
        "handled": handled,
        "event_type": event_type,
        "action_result": action_result,
        "timestamp": _now_iso(),
    }