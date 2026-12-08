"""Central configuration for the Homzy broker brain.

Everything is read from environment variables (optionally a .env file) so the
non-technical operator can change the persona, brand, or LLM engine without
touching code. See .env.example for the full list.
"""
from __future__ import annotations

import os
from pathlib import Path

# Load .env if python-dotenv is available (optional dependency).
try:
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
except Exception:
    pass

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
FRONTEND_DIR = PROJECT_ROOT / "frontend"


def _get(name: str, default: str) -> str:
    value = os.environ.get(name)
    return value if value not in (None, "") else default


# --- LLM engine (all free options) --------------------------------------
# ollama  -> local, free, no key, runs on this PC      (default)
# gemini  -> Google AI Studio free tier, needs a free key
# mock    -> no AI engine; templated replies only (instant preview)
LLM_PROVIDER = _get("LLM_PROVIDER", "ollama").lower()

OLLAMA_HOST = _get("OLLAMA_HOST", "http://127.0.0.1:11434")
OLLAMA_MODEL = _get("OLLAMA_MODEL", "qwen2.5:7b")

GEMINI_API_KEY = _get("GEMINI_API_KEY", "")
# gemini-2.5-flash: strongest reasoning on the free tier (llm.py falls back to
# other free models if it's rate-limited).
GEMINI_MODEL = _get("GEMINI_MODEL", "gemini-2.5-flash")
# Public (client) chat runs on the ~4x cheaper Lite model; brokers keep the main one.
GEMINI_MODEL_PUBLIC = _get("GEMINI_MODEL_PUBLIC", "gemini-flash-lite-latest")
# Client messages per conversation before the chat asks for a phone number
# instead of calling the AI again (cost cap; 0 = no cap).
PUBLIC_CHAT_MAX_MESSAGES = int(_get("PUBLIC_CHAT_MAX_MESSAGES", "15"))

# --- Brand / persona -----------------------------------------------------
BRAND_NAME = _get("BRAND_NAME", "Homzy")
BROKER_NAME = _get("BROKER_NAME", "Homzy")

# --- Supabase catalog (developers/projects/units feed the chat) ---------
SUPABASE_URL = _get("SUPABASE_URL", "")
SUPABASE_KEY = _get("SUPABASE_ANON_KEY", "")

# Run a second LLM call to extract search criteria across the whole
# conversation. On by default now (the stronger model understands nuance the
# heuristics miss, e.g. "something cheap near services"), for better matches.
LLM_EXTRACT = _get("LLM_EXTRACT", "1") == "1"

# --- Admin panel (Phase 2) ----------------------------------------------
# Optional password for the listings admin panel. Leave empty for local,
# single-user use; set it before exposing Homzy on a network.
ADMIN_TOKEN = _get("ADMIN_TOKEN", "")

# True on a serverless/public host (Vercel sets these). Used to FAIL CLOSED:
# the admin panel is refused on a public deployment unless ADMIN_TOKEN is set,
# so an unconfigured deploy can never expose read/write of the inventory.
IS_HOSTED = bool(os.environ.get("VERCEL") or os.environ.get("VERCEL_ENV")
                 or os.environ.get("AWS_LAMBDA_FUNCTION_NAME"))

# --- Web Push (broker follow-up reminders) -------------------------------
# Background notifications to the broker's device, even when the app is closed.
# The PUBLIC key is safe to ship in the frontend; the PRIVATE key must stay a
# server secret (set it in the Vercel env, never commit it).
VAPID_PUBLIC_KEY = _get(
    "VAPID_PUBLIC_KEY",
    "BCuomI2RTVdHmy0pjZciv6j5VdG8n5-K_3wJ15-6EyFRv_2Jcb9UOPJxcaDPbPpBVivBdFQqW2lh4gCAISxcfxI",
)
VAPID_PRIVATE_KEY = _get("VAPID_PRIVATE_KEY", "")
VAPID_SUBJECT = _get("VAPID_SUBJECT", "mailto:hello@homzy-ai.com")

# Shared secret for the daily reminder job. It guards the /api/push endpoint
# AND authenticates the secret-gated SECURITY DEFINER RPCs that read due
# follow-ups + prune dead subscriptions — so no service_role key is needed.
PUSH_CRON_TOKEN = _get("PUSH_CRON_TOKEN", "")

# --- Phone verification codes over WhatsApp (Meta Cloud API) -------------------
# Off until both are set in Vercel. OTP_WA_TOKEN is a permanent System User
# token (secret — never commit it); OTP_WA_PHONE_ID is the sender's
# "Phone number ID" from WhatsApp Manager. The template is an Authentication
# template with a copy-code button, approved in Arabic ("ar") and English ("en").
OTP_WA_TOKEN = _get("OTP_WA_TOKEN", "")
OTP_WA_PHONE_ID = _get("OTP_WA_PHONE_ID", "")
OTP_WA_TEMPLATE = _get("OTP_WA_TEMPLATE", "homzy_otp")
OTP_WA_API_VERSION = _get("OTP_WA_API_VERSION", "v24.0")

# --- Lead notification email (a client asks a sales rep to contact them) ------
# SMTP is optional: if not configured, the lead is still recorded (visible in
# /inbox) — the email is just an extra. Spacemail: mail.spacemail.com:465 (SSL).
SMTP_HOST = _get("SMTP_HOST", "mail.spacemail.com")
SMTP_PORT = int(_get("SMTP_PORT", "465"))
SMTP_USER = _get("SMTP_USER", "")
SMTP_PASS = _get("SMTP_PASS", "")
LEAD_NOTIFY_FROM = _get("LEAD_NOTIFY_FROM", "") or SMTP_USER
LEAD_NOTIFY_TO = _get("LEAD_NOTIFY_TO", "hello@homzy-ai.com")

# --- WhatsApp Cloud API (HOMZY OS Phase 7) ---------------------------------
# Meta WhatsApp Cloud API. Empty => the WhatsApp inbox is dormant (messages can
# still be logged manually) and outbound send returns not_configured. To go
# live, set these in the Vercel env:
#   WA_PHONE_ID    the WhatsApp Business phone-number id (graph API)
#   WA_TOKEN       a permanent access token for that number
#   WA_VERIFY_TOKEN  an arbitrary string you also enter in Meta's webhook setup
# The inbound webhook authenticates to Supabase with the shared PUSH_CRON_TOKEN
# (secret-gated definer RPC), so no service_role key is needed.
WA_PHONE_ID = _get("WA_PHONE_ID", "")
WA_TOKEN = _get("WA_TOKEN", "")
WA_VERIFY_TOKEN = _get("WA_VERIFY_TOKEN", "")
WA_API_BASE = _get("WA_API_BASE", "https://graph.facebook.com/v21.0")


# --- Payment gateway (Kashier default; Paymob also supported) --------------
# Which provider to use: "kashier" or "paymob".
PAYMENT_PROVIDER = _get("PAYMENT_PROVIDER", "kashier").lower()

# Kashier — set in the Vercel env. Empty => payments off (mock/trial still work).
KASHIER_MID = _get("KASHIER_MID", "")          # Merchant ID, e.g. MID-123-456
KASHIER_API_KEY = _get("KASHIER_API_KEY", "")  # Secret key (HPP hash + webhook)
KASHIER_MODE = _get("KASHIER_MODE", "test")    # test | live
KASHIER_CHECKOUT = _get("KASHIER_CHECKOUT", "https://checkout.kashier.io")

# --- Paymob (Accept) payment gateway --------------------------------------
# Server secrets — set in the Vercel env, never committed. Empty => payments off
# (the mock/trial paths keep working). Test with Paymob's test keys first.
PAYMOB_SECRET_KEY = _get("PAYMOB_SECRET_KEY", "")
PAYMOB_PUBLIC_KEY = _get("PAYMOB_PUBLIC_KEY", "")
PAYMOB_HMAC = _get("PAYMOB_HMAC", "")
# Comma-separated integration IDs (card / wallet) from Paymob → Payment Integrations.
PAYMOB_INTEGRATION_IDS = _get("PAYMOB_INTEGRATION_IDS", "")
PAYMOB_BASE = _get("PAYMOB_BASE", "https://accept.paymob.com")
# --- EasyKash (Direct Pay, hosted page) ----------------------------------------
# PAYMENT_PROVIDER=easykash. Both values come from EasyKash › Settings › Integration
# Settings (https://www.easykash.net/seller/cash-api) — set them in the Vercel env only.
# The HMAC secret appears there after the Callback URL is saved. Empty => payments off.
EASYKASH_API_KEY = _get("EASYKASH_API_KEY", "")
EASYKASH_HMAC_SECRET = _get("EASYKASH_HMAC_SECRET", "")
EASYKASH_BASE = _get("EASYKASH_BASE", "https://back.easykash.net")
# Payment option IDs shown on the hosted page (docs): 2 card, 4 mobile wallet,
# 5 cash through Fawry, 6 Meeza, 31 Apple Pay. Only options enabled on the account appear.
EASYKASH_OPTIONS = _get("EASYKASH_OPTIONS", "2,4,5,6,31")
# Instalment options, added for yearly plans and any payment from EASYKASH_INSTALLMENT_MIN
# EGP up (docs IDs): 8/9/10 NBE 6/12/18 months, 17 ValU, 21 Aman instalments, 22 Souhoula,
# 23 Contact, 32 TRU, 33 Klivvr. Each provider applies its own minimum and approval.
EASYKASH_INSTALLMENT_OPTIONS = _get("EASYKASH_INSTALLMENT_OPTIONS", "8,9,10,17,21,22,23,32,33")
EASYKASH_INSTALLMENT_MIN = _get("EASYKASH_INSTALLMENT_MIN", "1500")
# Hours a Fawry/Aman cash voucher stays payable (EasyKash default is 3).
EASYKASH_CASH_EXPIRY = _get("EASYKASH_CASH_EXPIRY", "24")

# Where the browser returns after paying, and where Paymob POSTs the result.
PUBLIC_SITE = _get("PUBLIC_SITE", "https://homzy-ai.com")
API_SITE = _get("API_SITE", "https://homzy-jet.vercel.app")

# --- Behaviour -----------------------------------------------------------
MAX_RESULTS = int(_get("MAX_RESULTS", "4"))
LLM_TEMPERATURE = float(_get("LLM_TEMPERATURE", "0.6"))
