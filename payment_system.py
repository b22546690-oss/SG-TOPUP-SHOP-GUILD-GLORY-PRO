"""Secure EasyPay transaction verification and credit fulfillment helpers."""
import asyncio, json, time, secrets
from datetime import datetime
import aiohttp

VERIFY_URL = "https://easypay.com.trustedpoint.site/integrations/php/verify-transaction.php"

async def verify_transaction(order, trx_id, brand_key):
    payload = {
        "order_id": order["order_id"],
        "trx_id": trx_id.upper().strip(),
        "amount": int(order["amount"]),
        "method_code": order["method_code"],
    }
    timeout = aiohttp.ClientTimeout(total=20)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.post(
            VERIFY_URL, json=payload,
            headers={"Authorization": "Bearer " + brand_key, "Content-Type": "application/json"}
        ) as response:
            raw = await response.text()
            try:
                data = json.loads(raw)
            except Exception:
                data = {}
            if response.status != 200:
                message = data.get("message") or data.get("error") or ("Provider HTTP " + str(response.status))
                return False, str(message)
    if not isinstance(data, dict):
        return False, "Invalid provider response"
    nested = data.get("data") if isinstance(data.get("data"), dict) else {}
    status = str(data.get("status") or nested.get("status") or "").lower()
    ok = data.get("success") is True or data.get("ok") is True or data.get("verified") is True or nested.get("success") is True or nested.get("ok") is True or nested.get("verified") is True or status in ("success", "verified", "approved", "completed")
    if not ok:
        return False, str(data.get("message") or data.get("error") or "Transaction not verified")
    return True, data
