"""Payment gateways: EasyKash, Kashier or Paymob (config.PAYMENT_PROVIDER).

Paymob (Accept) — Unified Intention API.

Flow: the browser asks /api/pay/create → we compute the amount SERVER-SIDE,
create a pay_intent (server-authoritative), create a Paymob intention with the
Secret Key, and return the hosted checkout URL. After payment Paymob POSTs to
/api/pay/webhook; we verify the HMAC and settle the intent (confirm booking /
activate subscription / top up wallet) idempotently.

All secrets come from the Vercel env (config). If unset, payments are simply
off and the trial/mock paths keep working.
"""
from __future__ import annotations

import hashlib
import hmac as _hmac
from typing import Any

from . import config, notify

# Shared server secret for the payment RPCs — from the environment (Vercel:
# PUSH_CRON_TOKEN), never hard-coded: this repo is public. The database only
# stores its sha256 (public._check_cron_key).
TOKEN = config.PUSH_CRON_TOKEN

# Order Paymob concatenates transaction fields in, to compute the callback HMAC.
_HMAC_ORDER = [
    "amount_cents", "created_at", "currency", "error_occured",
    "has_parent_transaction", "id", "integration_id", "is_3d_secure",
    "is_auth", "is_capture", "is_refunded", "is_standalone_payment",
    "is_voided", "order", "owner", "pending", "source_data.pan",
    "source_data.sub_type", "source_data.type", "success",
]


def enabled() -> bool:
    p = config.PAYMENT_PROVIDER
    if p == "kashier":
        return bool(config.KASHIER_MID and config.KASHIER_API_KEY)
    if p == "paymob":
        return bool(config.PAYMOB_SECRET_KEY and config.PAYMOB_PUBLIC_KEY
                    and config.PAYMOB_INTEGRATION_IDS)
    if p == "easykash":
        return bool(config.EASYKASH_API_KEY and config.EASYKASH_HMAC_SECRET)
    return False


# ---------------------------------------------------------------------------
# EasyKash — Direct Pay (hosted page). Docs: easykash.gitbook.io/easykash-apis-documentation
#   create : POST {base}/api/directpayv1/pay   (header authorization: API key) → {redirectUrl}
#   result : EasyKash calls the Callback URL saved in the merchant dashboard, ONLY for
#            PAID payments, signed with HMAC-SHA512 over 7 fields (below)
#   inquiry: POST {base}/api/cash-api/inquire {customerReference} → {status, Amount, …}
# Our customerReference is the pay_intent id. A payment is settled only when the
# signature is valid AND the inquiry API confirms PAID AND the paid amount covers the
# intent (pay_settle_checked) — so a replayed or forged callback can't activate anything.
# ---------------------------------------------------------------------------
_EK_SIGNED = ["ProductCode", "Amount", "ProductType", "PaymentMethod", "status",
              "easykashRef", "customerReference"]


def _ek_mobile(phone: str) -> str:
    """EasyKash wants a local Egyptian mobile like 01012345678."""
    d = "".join(ch for ch in str(phone or "") if ch.isdigit())
    if d.startswith("0020"):
        d = d[4:]
    elif d.startswith("20") and len(d) == 12:
        d = d[2:]
    if len(d) == 10 and d.startswith("1"):
        d = "0" + d
    return d if (len(d) == 11 and d.startswith("01")) else "01000000000"


def _ids(csv: str) -> list[int]:
    return [int(x) for x in str(csv or "").split(",") if x.strip().isdigit()]


def easykash_installments_for(kind: str, ref: dict, amount: float) -> bool:
    """Instalments (ValU, banks, Souhoula…) are offered on yearly plans and on any
    payment from EASYKASH_INSTALLMENT_MIN up; small payments stay card/wallet/cash."""
    if kind == "subscription" and (ref or {}).get("cycle") == "yearly":
        return True
    try:
        return float(amount) >= float(config.EASYKASH_INSTALLMENT_MIN or 0)
    except (TypeError, ValueError):
        return False


def _easykash_checkout(intent_id: str, amount: float, currency: str,
                       name: str, email: str, phone: str, installments: bool = False) -> dict[str, Any]:
    import requests
    opts = _ids(config.EASYKASH_OPTIONS)
    if installments:
        opts += [i for i in _ids(config.EASYKASH_INSTALLMENT_OPTIONS) if i not in opts]
    body: dict[str, Any] = {
        "amount": round(float(amount), 2),
        "currency": currency or "EGP",
        "cashExpiry": int(config.EASYKASH_CASH_EXPIRY or 3),
        "name": (name or "Homzy User")[:80],
        "email": email or "customer@homzy-ai.com",
        "mobile": _ek_mobile(phone),
        "redirectUrl": config.PUBLIC_SITE.rstrip("/") + "/pay/return",
        "customerReference": str(intent_id),
    }
    if opts:
        body["paymentOptions"] = opts
    try:
        r = requests.post(config.EASYKASH_BASE.rstrip("/") + "/api/directpayv1/pay",
                          headers={"authorization": config.EASYKASH_API_KEY,
                                   "Content-Type": "application/json"},
                          json=body, timeout=25)
        data = r.json() if r.content else {}
    except Exception as exc:  # pragma: no cover
        return {"ok": False, "error": "easykash_unreachable", "detail": str(exc)[:200]}
    url = data.get("redirectUrl") if isinstance(data, dict) else None
    if r.status_code >= 300 or not url:
        return {"ok": False, "error": "easykash_error", "detail": (data or r.text[:300])}
    return {"ok": True, "checkout_url": url, "intent_id": str(intent_id)}


def easykash_signature_ok(fields: dict) -> bool:
    """HMAC-SHA512 (hex) of the 7 signed fields' values joined with nothing, keyed with the
    HMAC secret. Verified against the docs' own example (secret da9fe305…, data
    EDV447111.00Direct PayCash Through FawryPAID2911105009TEST11111 → 0bd9ce50…29d1d0)."""
    secret = config.EASYKASH_HMAC_SECRET
    received = str((fields or {}).get("signatureHash") or "")
    if not secret or not received:
        return False
    data = "".join("" if fields.get(k) is None else str(fields.get(k)) for k in _EK_SIGNED)
    digest = _hmac.new(secret.encode(), data.encode(), hashlib.sha512).hexdigest()
    return _hmac.compare_digest(digest, received.lower())


def easykash_inquire(customer_reference: str) -> dict[str, Any]:
    import requests
    try:
        r = requests.post(config.EASYKASH_BASE.rstrip("/") + "/api/cash-api/inquire",
                          headers={"authorization": config.EASYKASH_API_KEY,
                                   "Content-Type": "application/json"},
                          json={"customerReference": str(customer_reference)}, timeout=20)
        data = r.json() if r.content else {}
        return data if (r.ok and isinstance(data, dict)) else {"error": f"http_{r.status_code}"}
    except Exception as exc:  # pragma: no cover
        return {"error": str(exc)[:200]}


def _ek_amount(v: Any) -> float | None:
    try:
        return float(str(v).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def easykash_confirm_and_settle(customer_reference: str) -> dict[str, Any]:
    """Ask EasyKash for the payment's real status and settle the intent if it is PAID.
    Safe to call any number of times (from the callback or the return page)."""
    import uuid
    ref = str(customer_reference or "").strip()
    try:
        uuid.UUID(ref)
    except ValueError:
        return {"ok": False, "error": "bad_reference"}
    inq = easykash_inquire(ref)
    status = str(inq.get("status") or "").upper()
    if status != "PAID":
        return {"ok": True, "status": status or "UNKNOWN", "settled": False,
                "voucher": inq.get("voucher"), "method": inq.get("PaymentMethod")}
    try:
        res = _rpc("pay_settle_checked", {"p_key": TOKEN, "p_intent": ref,
                                          "p_provider_ref": str(inq.get("easykashRef") or ""),
                                          "p_provider": "easykash",
                                          "p_paid": _ek_amount(inq.get("Amount"))})
    except Exception as exc:  # pragma: no cover
        return {"ok": False, "error": "settle_failed", "detail": str(exc)[:200]}
    return {"ok": bool(res and res.get("ok")), "status": "PAID", "settled": bool(res and res.get("ok")), "settle": res}


def handle_easykash_callback(fields: dict) -> dict[str, Any]:
    """The Callback URL. EasyKash sends it only for PAID payments; we verify the
    signature, then confirm with the inquiry API before settling (the signed string
    has no timestamp, so a replayed callback must not be enough on its own)."""
    fields = fields or {}
    if not any(fields.get(k) for k in ("signatureHash", "customerReference", "easykashRef")):
        return {"ok": True, "ping": True}          # EasyKash / the dashboard checking the URL works
    if not easykash_signature_ok(fields):
        return {"ok": False, "error": "bad_signature"}
    if str(fields.get("status") or "").upper() != "PAID":
        return {"ok": True, "ignored": fields.get("status")}
    return easykash_confirm_and_settle(str(fields.get("customerReference") or ""))


def _hs256(key: str, msg: str) -> str:
    return _hmac.new(key.encode(), msg.encode(), hashlib.sha256).hexdigest()


def _kashier_checkout(intent_id: str, amount: float, currency: str) -> str:
    """Build the Kashier Hosted Payment Page URL (signed)."""
    from urllib.parse import quote
    mid = config.KASHIER_MID
    amt = f"{amount:.2f}"
    path = f"/?payment={mid}.{intent_id}.{amt}.{currency}"
    h = _hs256(config.KASHIER_API_KEY, path)
    params = {
        "merchantId": mid, "orderId": intent_id, "amount": amt, "currency": currency,
        "hash": h, "mode": config.KASHIER_MODE,
        "merchantRedirect": config.PUBLIC_SITE.rstrip("/") + "/pay/return",
        "serverWebhook": config.API_SITE.rstrip("/") + "/api/pay/webhook",
        "allowedMethods": "card,wallet", "display": "ar", "redirectMethod": "get",
    }
    qs = "&".join(f"{k}={quote(str(v))}" for k, v in params.items())
    return config.KASHIER_CHECKOUT.rstrip("/") + "/?" + qs


def handle_kashier_webhook(payload: dict) -> dict[str, Any]:
    """Validate the Kashier webhook signature (over its own signatureKeys) and settle."""
    data = (payload or {}).get("data") or {}
    keys = data.get("signatureKeys") or []
    if not keys:
        return {"ok": False, "error": "no_signature_keys"}
    qs = "&".join(f"{k}={data.get(k)}" for k in keys)
    sig = _hs256(config.KASHIER_API_KEY, qs)
    if not _hmac.compare_digest(sig, str(data.get("signature") or "")):
        return {"ok": False, "error": "bad_signature"}
    status = str(data.get("status") or "").upper()
    if status not in ("SUCCESS", "PAID", "APPROVED"):
        return {"ok": True, "ignored": status}
    ref = data.get("merchantOrderId") or data.get("orderId")
    if not ref:
        return {"ok": False, "error": "no_reference"}
    txn = data.get("transactionId") or data.get("kashierOrderId") or data.get("orderReference") or ""
    try:
        res = _rpc("pay_settle", {"p_key": TOKEN, "p_intent": str(ref), "p_provider_ref": str(txn)})
        return {"ok": True, "settle": res}
    except Exception as exc:  # pragma: no cover
        return {"ok": False, "error": "settle_failed", "detail": str(exc)}


def _headers() -> dict[str, str]:
    return {"apikey": config.SUPABASE_KEY,
            "Authorization": "Bearer " + config.SUPABASE_KEY,
            "Content-Type": "application/json"}


def _rpc(fn: str, args: dict) -> Any:
    import requests
    r = requests.post(config.SUPABASE_URL.rstrip("/") + "/rest/v1/rpc/" + fn,
                      headers=_headers(), json=args, timeout=20)
    r.raise_for_status()
    t = r.text
    return __import__("json").loads(t) if t else None


def _integration_ids() -> list[int]:
    out = []
    for x in (config.PAYMOB_INTEGRATION_IDS or "").split(","):
        x = x.strip()
        if x.isdigit():
            out.append(int(x))
    return out


def _amount_for(kind: str, ref: dict, user: dict, token: str) -> tuple[float, str, str]:
    """Return (amount, currency, human_name) computed server-side, or raise."""
    import requests
    hdr = {"apikey": config.SUPABASE_KEY, "Authorization": "Bearer " + token}
    base = config.SUPABASE_URL.rstrip("/") + "/rest/v1"
    if kind == "booking":
        bid = ref.get("booking_id")
        r = requests.get(base + "/stay_bookings",
                         params={"id": "eq." + str(bid),
                                 "select": "total_amount,currency,status,guest_id"},
                         headers=hdr, timeout=15)
        rows = r.json() if r.ok else []
        if not rows:
            raise ValueError("booking_not_found")
        b = rows[0]
        if b.get("guest_id") != user.get("id"):
            raise ValueError("not_your_booking")
        if b.get("status") != "payment_pending":
            raise ValueError("not_payable")
        return float(b["total_amount"]), b.get("currency") or "EGP", "حجز Homzy Stays"
    if kind == "subscription":
        plan = ref.get("plan"); cycle = ref.get("cycle") or "monthly"
        if plan not in ("basic", "pro", "team", "business") or cycle not in ("monthly", "yearly"):
            raise ValueError("bad_plan")
        r = requests.get(base + "/plan_limits",
                         params={"plan": "eq." + plan,
                                 "select": "price_monthly,price_yearly,name_ar,team_seats,extra_seat_price"},
                         headers=hdr, timeout=15)
        rows = r.json() if r.ok else []
        if not rows:
            raise ValueError("plan_not_found")
        p = rows[0]
        amt = float(p["price_yearly"] if cycle == "yearly" else p["price_monthly"])
        # Team plans: seats beyond the included ones are billed per seat (yearly = 10 months).
        included = int(p.get("team_seats") or 1)
        if plan in ("team", "business"):
            try:
                seats = int(ref.get("seats") or included)
            except (TypeError, ValueError):
                raise ValueError("bad_seats")
            if seats < included or seats > 500:
                raise ValueError("bad_seats")
            ref["seats"] = seats
            amt += (seats - included) * float(p.get("extra_seat_price") or 0) * (10 if cycle == "yearly" else 1)
        else:
            ref.pop("seats", None)
        return amt, "EGP", f"اشتراك Homzy {p.get('name_ar') or plan}"
    if kind == "ai_credits":
        r = requests.get(base + "/ai_topup_packs",
                         params={"key": "eq." + str(ref.get("pack") or ""), "select": "price,name_ar"},
                         headers=hdr, timeout=15)
        rows = r.json() if r.ok else []
        if not rows:
            raise ValueError("pack_not_found")
        # Top-ups only make sense on an active plan (trial or paid).
        cp = requests.post(base + "/rpc/current_plan", json={"p_uid": user.get("id")},
                           headers={**hdr, "Content-Type": "application/json"}, timeout=15)
        if not cp.ok or cp.json() == "free":
            raise ValueError("subscription_required")
        # plans without AI (Basic) can't buy AI messages — they upgrade instead
        has_ai = requests.post(base + "/rpc/_plan_has_ai", json={"p_plan": cp.json()},
                               headers={**hdr, "Content-Type": "application/json"}, timeout=15)
        if has_ai.ok and has_ai.json() is False:
            raise ValueError("ai_not_in_plan")
        return float(rows[0]["price"]), "EGP", rows[0].get("name_ar") or "رسائل ذكاء اصطناعي"
    if kind == "wallet":
        amt = float(ref.get("amount") or 0)
        if amt < 50 or amt > 100000:
            raise ValueError("bad_amount")
        return amt, "EGP", "شحن محفظة Homzy"
    raise ValueError("bad_kind")


def create_payment(token: str, kind: str, ref: dict) -> dict[str, Any]:
    """Verify the user, compute the amount, create the intent + Paymob intention,
    return the hosted checkout URL."""
    if not enabled():
        return {"ok": False, "error": "payments_not_configured"}
    user = notify.verify_user(token)
    if not user or not user.get("id"):
        return {"ok": False, "error": "not_authenticated"}
    try:
        amount, currency, name = _amount_for(kind, ref, user, token)
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    if amount <= 0:
        return {"ok": False, "error": "zero_amount"}

    prof = notify.get_profile(user["id"], token)
    full = (prof.get("full_name") or "Homzy User").strip()
    parts = full.split(" ", 1)
    first, last = parts[0], (parts[1] if len(parts) > 1 else "-")
    email = (prof.get("email") or user.get("email") or "customer@homzy-ai.com")
    phone = (prof.get("phone") or "+201000000000")

    intent_id = _rpc("pay_create_intent", {"p_key": TOKEN, "p_uid": user["id"],
                                           "p_kind": kind, "p_ref": ref, "p_amount": amount})

    if config.PAYMENT_PROVIDER == "kashier":
        return {"ok": True, "checkout_url": _kashier_checkout(str(intent_id), amount, currency),
                "intent_id": str(intent_id)}
    if config.PAYMENT_PROVIDER == "easykash":
        return _easykash_checkout(str(intent_id), amount, currency, full, email, phone,
                                  installments=easykash_installments_for(kind, ref, amount))

    cents = int(round(amount * 100))
    billing = {"first_name": first, "last_name": last, "email": email,
               "phone_number": phone, "country": "EG", "city": "Cairo",
               "state": "Cairo", "street": "NA", "building": "NA",
               "floor": "NA", "apartment": "NA", "postal_code": "NA"}
    body = {
        "amount": cents, "currency": currency,
        "payment_methods": _integration_ids(),
        "items": [{"name": name[:50], "amount": cents, "description": name, "quantity": 1}],
        "billing_data": billing,
        "customer": {"first_name": first, "last_name": last, "email": email},
        "special_reference": str(intent_id),
        "extras": {"intent_id": str(intent_id)},
        "notification_url": config.API_SITE.rstrip("/") + "/api/pay/webhook",
        "redirection_url": config.PUBLIC_SITE.rstrip("/") + "/pay/return",
    }
    import requests
    try:
        r = requests.post(config.PAYMOB_BASE.rstrip("/") + "/v1/intention/",
                          headers={"Authorization": "Token " + config.PAYMOB_SECRET_KEY,
                                   "Content-Type": "application/json"},
                          json=body, timeout=25)
        data = r.json() if r.content else {}
        if r.status_code >= 300 or not data.get("client_secret"):
            return {"ok": False, "error": "paymob_error", "detail": data or r.text[:300]}
    except Exception as exc:  # pragma: no cover
        return {"ok": False, "error": "paymob_unreachable", "detail": str(exc)}

    try:
        oid = data.get("id") or (data.get("intention_order_id"))
        if oid:
            _rpc("pay_set_order", {"p_key": TOKEN, "p_intent": str(intent_id), "p_order": str(oid)})
    except Exception:
        pass

    url = (config.PAYMOB_BASE.rstrip("/") + "/unifiedcheckout/?publicKey="
           + config.PAYMOB_PUBLIC_KEY + "&clientSecret=" + data["client_secret"])
    return {"ok": True, "checkout_url": url, "intent_id": str(intent_id)}


def _flat(obj: dict, path: str) -> str:
    cur: Any = obj
    for part in path.split("."):
        if isinstance(cur, dict):
            cur = cur.get(part)
        else:
            cur = None
    if isinstance(cur, bool):
        return "true" if cur else "false"
    if cur is None:
        return ""
    return str(cur)


def verify_hmac(obj: dict, received: str) -> bool:
    if not config.PAYMOB_HMAC or not received:
        return False
    concat = "".join(_flat(obj, k) for k in _HMAC_ORDER)
    digest = _hmac.new(config.PAYMOB_HMAC.encode(), concat.encode(), hashlib.sha512).hexdigest()
    return _hmac.compare_digest(digest, received)


def handle_webhook(payload: dict, received_hmac: str) -> dict[str, Any]:
    """Verify the provider signature and settle the matching intent. Idempotent."""
    if config.PAYMENT_PROVIDER == "kashier":
        return handle_kashier_webhook(payload)
    # --- Paymob ---
    obj = payload.get("obj") if isinstance(payload, dict) else None
    if not isinstance(obj, dict):
        obj = payload if isinstance(payload, dict) else {}
    if not verify_hmac(obj, received_hmac):
        return {"ok": False, "error": "bad_hmac"}
    if not obj.get("success"):
        return {"ok": True, "ignored": "not_successful"}
    order = obj.get("order") or {}
    ref = (order.get("merchant_order_id") or obj.get("special_reference")
           or (payload.get("extras") or {}).get("intent_id"))
    if not ref:
        return {"ok": False, "error": "no_reference"}
    try:
        res = _rpc("pay_settle", {"p_key": TOKEN, "p_intent": str(ref),
                                  "p_provider_ref": str(obj.get("id") or "")})
        return {"ok": True, "settle": res}
    except Exception as exc:  # pragma: no cover
        return {"ok": False, "error": "settle_failed", "detail": str(exc)}
