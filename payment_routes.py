import os, time, secrets, threading
from datetime import datetime
from firebase_store import load_json, save_json
from payment_system import verify_transaction

PAYMENTS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "payments.json")
LOCK = threading.RLock()

def build_payment_handlers(ctx):
    current_user = ctx["current_user"]
    load_settings = ctx["load_settings"]
    load_users = ctx["load_users"]
    save_users = ctx["save_users"]
    bot_log = ctx["bot_log"]

    def read_data():
        value = load_json("payments", PAYMENTS_FILE, {"orders": {}, "used_trx": {}})
        if not isinstance(value, dict): value = {"orders": {}, "used_trx": {}}
        value.setdefault("orders", {})
        value.setdefault("used_trx", {})
        return value

    def write_data(value):
        save_json("payments", PAYMENTS_FILE, value)

    def packages(settings):
        result = []
        for item in settings.get("payment_packages", []):
            try:
                amount, credits = int(item["amount"]), int(item["credits"])
                if amount > 0 and credits > 0: result.append({"amount": amount, "credits": credits})
            except Exception: pass
        return sorted(result, key=lambda item: item["amount"])

    def quote(amount, settings):
        for item in packages(settings):
            if item["amount"] == amount: return item["credits"]
        unit = max(1, int(settings.get("credit_price", 10) or 10))
        return amount // unit if amount > 0 and amount % unit == 0 else 0

    async def config(request):
        user = current_user(request)
        if not user: return __import__("aiohttp").web.json_response({"ok": False, "error": "Not logged in"}, status=401)
        st = load_settings()
        return __import__("aiohttp").web.json_response({
            "ok": True,
            "enabled": bool(st.get("payment_enabled", True) and st.get("brand_api_key") and (st.get("bkash_number") or st.get("nagad_number"))),
            "bkash_number": str(st.get("bkash_number", "")),
            "nagad_number": str(st.get("nagad_number", "")),
            "credit_price": int(st.get("credit_price", 10) or 10),
            "packages": packages(st),
        })

    async def create_order(request):
        from aiohttp import web
        user = current_user(request)
        if not user: return web.json_response({"ok": False, "error": "Not logged in"}, status=401)
        if user.get("username") in ("__admin__", "__owner__"):
            return web.json_response({"ok": False, "error": "Admin/Owner has unlimited credits"}, status=400)
        try:
            body = await request.json()
            method, amount = str(body.get("method_code", "")).upper().strip(), int(body.get("amount", 0))
            st = load_settings()
            if method not in ("BKASH", "NAGAD") or amount <= 0: raise ValueError("Choose bKash/Nagad and a valid amount")
            if not st.get("payment_enabled", True): return web.json_response({"ok": False, "error": "Payment gateway is disabled by admin"}, status=503)
            if not st.get("brand_api_key"): return web.json_response({"ok": False, "error": "Payment API is not configured"}, status=503)
            number = str(st.get("bkash_number" if method == "BKASH" else "nagad_number", "")).strip()
            if not number: return web.json_response({"ok": False, "error": "Payment number is not configured"}, status=503)
            credits = quote(amount, st)
            if credits <= 0: raise ValueError("Amount does not match a package or an exact credit-price multiple")
            order_id = "BZ" + datetime.utcnow().strftime("%y%m%d%H%M%S") + secrets.token_hex(3).upper()
            order = {"order_id": order_id, "username": user["username"], "method_code": method, "amount": amount, "credits": credits, "status": "pending", "created_at": time.time(), "expires_at": time.time()+1200}
            with LOCK:
                data = read_data()
                data["orders"][order_id] = order
                write_data(data)
            return web.json_response({"ok": True, "order": order, "payment_number": number})
        except (ValueError, TypeError) as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except Exception:
            return web.json_response({"ok": False, "error": "Could not create payment order"}, status=500)

    async def verify(request):
        from aiohttp import web
        user = current_user(request)
        if not user: return web.json_response({"ok": False, "error": "Not logged in"}, status=401)
        try:
            body = await request.json()
            order_id, trx_id = str(body.get("order_id", "")).strip(), str(body.get("trx_id", "")).strip().upper()
            if not order_id or len(trx_id) < 6 or len(trx_id) > 80:
                return web.json_response({"ok": False, "error": "Enter a valid TrxID"}, status=400)
            st = load_settings()
            brand_key = str(st.get("brand_api_key", "")).strip()
            if not brand_key: return web.json_response({"ok": False, "error": "Payment API is not configured"}, status=503)
            with LOCK:
                data = read_data()
                order = data["orders"].get(order_id)
                if not order or order.get("username") != user.get("username"):
                    return web.json_response({"ok": False, "error": "Order not found"}, status=404)
                if order.get("status") != "pending" or time.time() > float(order.get("expires_at", 0)):
                    return web.json_response({"ok": False, "error": "Order expired or already processed"}, status=409)
                if trx_id in data["used_trx"]:
                    return web.json_response({"ok": False, "error": "TrxID already used"}, status=409)
                snapshot = dict(order)
            ok, result = await verify_transaction(snapshot, trx_id, brand_key)
            if not ok: return web.json_response({"ok": False, "error": result}, status=400)
            with LOCK:
                data = read_data()
                order = data["orders"].get(order_id)
                if not order or order.get("status") != "pending" or trx_id in data["used_trx"]:
                    return web.json_response({"ok": False, "error": "Order or TrxID already processed"}, status=409)
                users = load_users()
                account = users.get(user["username"])
                if not account: return web.json_response({"ok": False, "error": "User not found"}, status=404)
                account["credits"] = int(account.get("credits", 0)) + int(order["credits"])
                save_users(users)
                order.update({"status": "paid", "trx_id": trx_id, "verified_at": time.time()})
                data["used_trx"][trx_id] = {"order_id": order_id, "username": user["username"], "used_at": time.time()}
                write_data(data)
                balance = account["credits"]
            bot_log("[PAYMENT] Verified " + order_id + " for @" + user["username"] + " +" + str(snapshot["credits"]) + " credits", "success")
            return web.json_response({"ok": True, "credits_added": snapshot["credits"], "new_balance": balance})
        except Exception as exc:
            bot_log("[PAYMENT] Verification failed: " + str(exc)[:150], "error")
            return web.json_response({"ok": False, "error": "Verification failed. Retry shortly."}, status=502)

    return {"config": config, "create_order": create_order, "verify": verify}
