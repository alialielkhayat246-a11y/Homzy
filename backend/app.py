"""FastAPI server: serves the chat UI and the broker API.

Run from the project root:
    python -m uvicorn backend.app:app --host 127.0.0.1 --port 8000
"""
from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import (FileResponse, HTMLResponse, JSONResponse,
                               PlainTextResponse, RedirectResponse, Response,
                               StreamingResponse)
import json as _json
import re
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from . import (ai_quota, broker, config, listings as listings_mod, llm, notify,
               otp, payments, push, seo, valuation, whatsapp)
from .crm_routes import legacy_lead_analysis, router as crm_sales_router

app = FastAPI(title="Homzy Broker")
app.include_router(crm_sales_router)

# Allow the web build (hosted on a different origin) to call the API.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class _HeadAsGet:
    """Answer HEAD like GET minus the body. FastAPI routes are GET-only, so HEAD got
    405 — and link-preview fetchers (WhatsApp) probe with HEAD first and then give
    up, showing a bare domain instead of the page's title and image."""

    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "HEAD":
            return await self.inner(scope, receive, send)

        async def send_headers_only(message):
            if message["type"] == "http.response.body":
                if not message.get("more_body"):
                    await send({"type": "http.response.body", "body": b""})
                return
            await send(message)

        await self.inner(dict(scope, method="GET"), receive, send_headers_only)


app.add_middleware(_HeadAsGet)

# Homzy Stays isn't open yet: its public pages show a "coming soon" page.
# The team can still see the real pages with ?preview=1 (remembered by a cookie).
_STAYS_PATHS = re.compile(r"^/(stays|my-stays|host)(/|$)")


@app.middleware("http")
async def _stays_soon(request: Request, call_next):
    if request.method in ("GET", "HEAD") and _STAYS_PATHS.match(request.url.path):
        if request.query_params.get("preview") == "1":
            resp = await call_next(request)
            resp.set_cookie("hz_stays_preview", "1", max_age=7 * 86400, samesite="lax")
            resp.headers["Cache-Control"] = "private, no-store"  # never let the CDN serve it to the public
            return resp
        if request.cookies.get("hz_stays_preview") != "1":
            return FileResponse(config.FRONTEND_DIR / "stays-soon.html",
                                headers={"Cache-Control": "no-store"})
        resp = await call_next(request)
        resp.headers["Cache-Control"] = "private, no-store"
        return resp
    return await call_next(request)

# Brand assets (logo etc.) — drop files into frontend/assets/ and they're served.
# The mkdir is best-effort: on a read-only host (e.g. Vercel) the dir is shipped
# in the bundle and creating it would fail, so we tolerate that.
_assets_dir = config.FRONTEND_DIR / "assets"
try:
    _assets_dir.mkdir(parents=True, exist_ok=True)
except OSError:
    pass
if _assets_dir.is_dir():
    app.mount("/assets", StaticFiles(directory=_assets_dir), name="assets")

# In-memory sessions: fine for Phase 1 (single tester). Not persisted.
SESSIONS: dict[str, dict[str, Any]] = {}


@app.get("/")
def index():
    return FileResponse(config.FRONTEND_DIR / "index.html")


@app.get("/app")
@app.get("/browse")
@app.get("/projects")
def browse_page():
    """Functional web browse page (developer projects + marketplace)."""
    return FileResponse(config.FRONTEND_DIR / "app.html")


# Marketing sections — each on its own page/link (shared shell in /assets).
@app.get("/features")
def features_page():
    return FileResponse(config.FRONTEND_DIR / "features.html")


@app.get("/areas")
def areas_page():
    return FileResponse(config.FRONTEND_DIR / "areas.html")


@app.get("/brokers")
def brokers_page():
    return FileResponse(config.FRONTEND_DIR / "brokers.html")


@app.get("/download")
def download_page():
    return FileResponse(config.FRONTEND_DIR / "download.html")


@app.get("/leads")
def leads_page():
    """Broker leads marketplace (browse leads, pay to reveal the phone)."""
    return FileResponse(config.FRONTEND_DIR / "leads.html")


@app.get("/clients")
def clients_page():
    """Broker CRM — manage clients through a sales pipeline, match units, and
    generate offers. Auth + CRUD run client-side against Supabase (RLS scopes
    every client row to owner_id = the signed-in broker)."""
    return FileResponse(config.FRONTEND_DIR / "clients.html")


@app.get("/crm")
def crm_page():
    """CRM workspace entry (HOMZY OS). Serves the My Day overview; the workspace
    sub-navigation (Overview / Clients / Deals / Performance) links to the
    existing /my-day, /clients, /deals, /insights routes so bookmarks keep
    working while the broker gets one coherent 'CRM' home."""
    return FileResponse(config.FRONTEND_DIR / "my-day.html")


@app.get("/crm-offer")
def crm_offer_page():
    return FileResponse(config.FRONTEND_DIR / "crm-offer.html", headers={"Referrer-Policy": "no-referrer", "Cache-Control": "no-store"})


@app.get("/my-day")
def my_day_page():
    """Broker 'My Day' workspace (HOMZY OS Phase 3): urgent/today/upcoming —
    overdue follow-ups, hot leads, tasks (crm_tasks) and viewings (crm_viewings)
    with one-click Call/WhatsApp/Complete. Data runs client-side over Supabase;
    RLS scopes every row to the signed-in broker (owner_id = auth.uid())."""
    return FileResponse(config.FRONTEND_DIR / "my-day.html")


@app.get("/insights")
def insights_page():
    """Broker performance analytics (HOMZY OS Phase 11): sales funnel, conversion
    rate, lead temperature/stage breakdowns, sources, and commission totals —
    aggregated by crm_broker_stats (SECURITY DEFINER, scoped to the caller's own
    rows via auth.uid())."""
    return FileResponse(config.FRONTEND_DIR / "insights.html")


@app.get("/deals")
def deals_page():
    """Broker 'Deals & Commission' board (HOMZY OS Phase 6): crm_deals pipeline
    (open/negotiation/reservation/won/lost) + the immutable crm_commission_ledger.
    Winning a deal runs crm_win_deal (7% configurable) which appends one ledger
    row. RLS scopes every row to owner_id = the signed-in broker."""
    return FileResponse(config.FRONTEND_DIR / "deals.html")


@app.get("/my-listings")
def my_listings_page():
    """Broker dashboard: post / edit / delete their own units (listings) with
    photos. Auth + all CRUD run client-side against Supabase (RLS scopes every
    row to owner_id = the signed-in broker)."""
    return FileResponse(config.FRONTEND_DIR / "my-listings.html")


@app.get("/team")
def team_page():
    """Agency & Team Management (CRM): create an agency workspace, invite/manage
    members, teams and RBAC roles. All isolated per-agency via Supabase RLS."""
    return FileResponse(config.FRONTEND_DIR / "team.html")


@app.get("/owners")
def owners_page():
    """Agency property-owner database and acquisition pipeline. Phone visibility,
    tenant scope and mutations are enforced by Supabase RPCs and RLS."""
    return FileResponse(config.FRONTEND_DIR / "owners.html")


@app.get("/sell")
def sell_page():
    """Public broker-acquisition landing ('list your unit on Homzy'). Shareable
    + indexable; its CTAs go to /my-listings (which handles login/registration)."""
    return FileResponse(config.FRONTEND_DIR / "sell.html")


@app.get("/map")
def map_page():
    """Interactive area map (Leaflet + OpenStreetMap). Gated like the rest of the
    app; markers are areas sized by project count, click → browse that area."""
    return FileResponse(config.FRONTEND_DIR / "map.html")


@app.get("/inbox")
def inbox_page():
    """Admin leads inbox — reads web_leads client-side with the admin's Google
    session; RLS restricts SELECT to profiles.is_admin, so non-admins see nothing."""
    return FileResponse(config.FRONTEND_DIR / "leads-inbox.html")


@app.get("/updates")
def catalog_updates_page():
    """Admin review queue for developer updates read from the WhatsApp groups;
    RLS limits catalog_updates to admins, and applying goes through an admin-only RPC."""
    return FileResponse(config.FRONTEND_DIR / "catalog-updates.html")


@app.get("/login")
def login_page():
    """Client sign-in / sign-up gate. Everything past the public homepage
    requires a session (see the head guard on the protected pages)."""
    return FileResponse(config.FRONTEND_DIR / "login.html")


@app.get("/welcome")
def welcome_page():
    """First-run role choice (user vs broker) after signing in."""
    return FileResponse(config.FRONTEND_DIR / "welcome.html")


@app.get("/broker-setup")
def broker_setup_page():
    """Broker onboarding: independent vs company details, before picking a plan."""
    return FileResponse(config.FRONTEND_DIR / "broker-setup.html")


@app.get("/join/{code}")
def join_team_page(code: str):
    """Team invite link: a salesperson signs up / signs in and joins the company."""
    return FileResponse(config.FRONTEND_DIR / "join.html")


@app.get("/account")
@app.get("/settings")
def account_page():
    """Account settings — profile, view mode (client/broker), account type."""
    return FileResponse(config.FRONTEND_DIR / "account.html")


# --- Homzy Stays (short-term rental marketplace) ------------------------
# Guest browse pages are PUBLIC (no login gate) so they can rank in Google;
# booking/host/dashboard actions require a session (checked client-side).
@app.get("/stays")
def stays_page():
    """Homzy Stays landing + search (public)."""
    return FileResponse(config.FRONTEND_DIR / "stays.html")


@app.get("/stays/host/{hid}")
def stay_host_profile_page(hid: str):
    """Public host reputation profile."""
    return FileResponse(config.FRONTEND_DIR / "host-profile.html")


_STAY_META_DEFAULT = (
    '<title>Homzy Stays</title>'
    '<meta name="description" content="تفاصيل الإقامة على Homzy Stays — الصور، '
    'المميزات، السعر، والحجز الآمن." />'
    '<link rel="canonical" href="https://homzy-ai.com/stays" />'
)


@app.get("/stays/{pid}")
def stay_detail_page(pid: str):
    """Public property detail + booking flow, with server-rendered SEO meta
    (title/description/OG/JSON-LD) injected so property pages rank in Google."""
    path = config.FRONTEND_DIR / "stay.html"
    try:
        page = path.read_text(encoding="utf-8")
        meta = None
        try:
            meta = seo.stay_meta(pid)
        except Exception:
            meta = None
        page = page.replace("<!--HZ_SEO-->", meta or _STAY_META_DEFAULT, 1)
        return HTMLResponse(page)
    except Exception:
        return FileResponse(path)


@app.get("/host")
def host_landing_page():
    """Become-a-host landing (Homzy Stays)."""
    return FileResponse(config.FRONTEND_DIR / "host.html")


@app.get("/pricing")
def pricing_page():
    """Broker subscription plans (public)."""
    return FileResponse(config.FRONTEND_DIR / "pricing.html")


# Public legal / contact pages (required by the Kashier payment gateway).
@app.get("/refund")
@app.get("/refund-policy")
def refund_page():
    """Refund & cancellation policy (reflects the real stay cancellation rules)."""
    return FileResponse(config.FRONTEND_DIR / "refund.html")


@app.get("/terms")
def terms_page():
    """Terms of use."""
    return FileResponse(config.FRONTEND_DIR / "terms.html")


@app.get("/privacy")
def privacy_page():
    """Privacy policy."""
    return FileResponse(config.FRONTEND_DIR / "privacy.html")


@app.get("/delete-account")
def delete_account_page():
    """Public account-deletion instructions for mobile store disclosures."""
    return FileResponse(config.FRONTEND_DIR / "delete-account.html")


@app.get("/contact")
def contact_page():
    """Contact us (email / phone / WhatsApp)."""
    return FileResponse(config.FRONTEND_DIR / "contact.html")


@app.get("/community")
@app.get("/community/{area_slug}")
def community_page(area_slug: str = ""):
    """Per-area broker community chat (co-broking). Brokers only. `/community`
    is the area hub (every Greater-Cairo + Alexandria area); `/community/<slug>`
    opens that one area's live chat. The slug is read + validated client-side."""
    return FileResponse(config.FRONTEND_DIR / "community.html")


# Host dashboard — one page, tab chosen from the path (properties/new/calendar/
# bookings/earnings/reviews/verification). All require a session (client-side gate).
@app.get("/host/properties")
@app.get("/host/properties/new")
@app.get("/host/properties/{pid}")
@app.get("/host/calendar")
@app.get("/host/bookings")
@app.get("/host/earnings")
@app.get("/host/reviews")
@app.get("/host/verification")
@app.get("/host/profile")
def host_dashboard_page(pid: str = ""):
    return FileResponse(config.FRONTEND_DIR / "host-dashboard.html")


@app.get("/my-stays")
def my_stays_page():
    """Guest bookings dashboard."""
    return FileResponse(config.FRONTEND_DIR / "my-stays.html")


@app.get("/my-stays/{bid}")
def my_stay_detail_page(bid: str = ""):
    return FileResponse(config.FRONTEND_DIR / "my-stays.html")


# Same HTML for every visitor -> let Vercel's CDN serve repeats for 5 min and
# refresh in the background (stale-while-revalidate) instead of re-rendering.
_EDGE_CACHE_PAGE = {"Cache-Control": "public, max-age=0, s-maxage=300, stale-while-revalidate=3600"}

# Cached project search (same filters -> same answer). Browsers hit /api/search;
# Vercel's CDN answers repeats for 60 s, so the database only sees new queries.
_SEARCH_KEYS = {"p_q": str, "p_areas": list, "p_min": int, "p_max": int, "p_beds": int,
                "p_ready": str, "p_sort": str, "p_limit": int, "p_offset": int}
_SEARCH_MEMO: dict = {}


@app.get("/api/search")
def api_search(a: str = "{}"):
    try:
        raw = _json.loads(a)
        args = {}
        for k, t in _SEARCH_KEYS.items():
            v = raw.get(k)
            if v is None:
                args[k] = None
            elif t is list:
                args[k] = [str(x)[:60] for x in v][:20] if isinstance(v, list) else None
            elif t is int:
                args[k] = int(v)
            else:
                args[k] = str(v)[:80]
        args["p_limit"] = max(1, min(int(args.get("p_limit") or 12), 200))
        args["p_offset"] = max(0, int(args.get("p_offset") or 0))
        args["p_sort"] = args.get("p_sort") or "newest"
        args["p_since"] = None
    except Exception:
        return JSONResponse({"error": "bad search"}, status_code=400)
    key = _json.dumps(args, sort_keys=True, ensure_ascii=False)
    hit = _SEARCH_MEMO.get(key)
    if hit and _time.time() - hit[0] < 60:
        rows = hit[1]
    else:
        try:
            rows = seo._rpc("search_projects", args)
        except Exception:
            return JSONResponse({"error": "search unavailable"}, status_code=502)
        if len(_SEARCH_MEMO) > 500:
            _SEARCH_MEMO.clear()
        _SEARCH_MEMO[key] = (_time.time(), rows)
    return JSONResponse(rows, headers={"Cache-Control": "public, max-age=0, s-maxage=60, stale-while-revalidate=300"})


# Public, crawlable per-project / per-listing pages (outside the login gate) so
# broker + developer units can rank in Google; the contact action stays gated.
@app.get("/project/{pid}")
def project_page(pid: str):
    try:
        page = seo.render_project(pid)
    except Exception:
        page = None
    if not page:
        return HTMLResponse(_not_found_html(), status_code=404)
    return HTMLResponse(page, headers=_EDGE_CACHE_PAGE)


@app.get("/listing/{lid}")
def listing_page(lid: str):
    try:
        page = seo.render_listing(lid)
    except Exception:
        page = None
    if not page:
        return HTMLResponse(_not_found_html(), status_code=404)
    return HTMLResponse(page, headers=_EDGE_CACHE_PAGE)


@app.api_route("/api/moderation/run", methods=["GET", "POST"])
async def moderation_run(limit: int = 1):
    """Review queued listings (photos + text) — called right after a broker
    publishes, and every few minutes by the scheduler for app / AXIS ONE
    listings. Only touches listings already waiting, so it's safe to expose."""
    from . import moderation
    done = await run_in_threadpool(moderation.run, max(1, min(limit, 3)))
    return {"reviewed": done}


@app.post("/api/catalog/audit-locations")
async def audit_locations(request: Request, limit: int = 1, project_id: str | None = None,
                          shard: int = 0, mod: int = 1):
    """Location audit worker (see backend/location_audit.py). Costs Gemini calls,
    so only the scheduler / admin script with the cron key may run it."""
    import hmac
    from . import location_audit
    key = request.headers.get("x-cron-key") or ""
    if not config.PUSH_CRON_TOKEN or not hmac.compare_digest(key, config.PUSH_CRON_TOKEN):
        raise HTTPException(status_code=403, detail="forbidden")
    done = await run_in_threadpool(location_audit.run, max(1, min(limit, 3)), project_id,
                                 max(0, shard), max(1, mod))
    return {"checked": done}


@app.get("/admin/locations")
def admin_locations_page():
    """Project locations the audit wasn't sure about."""
    return FileResponse(config.FRONTEND_DIR / "admin-locations.html")


@app.get("/admin/listings")
def admin_listings_page():
    """Listings the automatic review flagged or wasn't sure about."""
    return FileResponse(config.FRONTEND_DIR / "admin-listings.html")


@app.get("/og/listing/{lid}.jpg")
def listing_share_card(lid: str, sq: int = 0):
    """Branded share image of a published unit: the og:image of /listing/{id}
    (1200x630) or, with ?sq=1, a 1080x1080 post for Instagram."""
    import requests
    from . import sharecard  # imported here so an image-stack problem never takes the site down
    if not re.fullmatch(r"[0-9a-f-]{36}", lid):
        return Response(status_code=404)
    try:
        rows = seo._get(f"/listings?select=title,purpose,price,area,bedrooms,bathrooms,size_sqm,"
                        f"listing_media(url,sort)&id=eq.{lid}&status=eq.active&limit=1")
    except Exception:
        rows = None
    if not rows:
        return Response(status_code=404)
    l = rows[0]
    media = sorted(l.get("listing_media") or [], key=lambda m: m.get("sort") or 0)
    photo = None
    if media and media[0].get("url"):
        try:
            r = requests.get(media[0]["url"], timeout=15)
            photo = r.content if r.ok else None
        except Exception:
            photo = None
    try:
        c = (seo._rpc("listing_contact", {"p_lid": lid}) or [{}])[0]
    except Exception:
        c = {}
    try:
        img = sharecard.render(l, photo, square=bool(sq), company=c.get("company") or c.get("full_name") or "")
    except Exception:
        if media and media[0].get("url"):
            return RedirectResponse(media[0]["url"], status_code=302)
        return Response(status_code=404)
    return Response(img, media_type="image/jpeg",
                    headers={"Cache-Control": "public, max-age=3600, s-maxage=86400, stale-while-revalidate=604800"})


@app.get("/area/{slug}")
def area_page(slug: str):
    try:
        page = seo.render_area(slug)
    except Exception:
        page = None
    if not page:
        return HTMLResponse(_not_found_html(), status_code=404)
    return HTMLResponse(page, headers=_EDGE_CACHE_PAGE)


def _not_found_html() -> str:
    return ('<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8">'
            '<meta name="robots" content="noindex"><title>Homzy — غير موجود</title>'
            '<link rel="icon" href="/favicon.ico">'
            '<style>body{font-family:system-ui,Cairo,sans-serif;background:#F7F3EC;color:#0B1D36;'
            'display:flex;min-height:100vh;align-items:center;justify-content:center;margin:0;text-align:center}'
            'a{color:#0B5563;font-weight:800}</style></head><body><div><h1>الصفحة مش موجودة</h1>'
            '<p>العقار ده مش متاح دلوقتي. <a href="/app">اتصفّح باقي المشاريع</a></p></div></body></html>')


# ---------------------------------------------------------------------------
# SEO: robots.txt + sitemap.xml (public marketing pages only).
# ---------------------------------------------------------------------------
SEO_BASE = "https://homzy-ai.com"
# Public, crawlable pages: the homepage + the areas hub (its cards link to the
# per-area landing pages, which the sitemap also lists). The rest of the app
# stays behind the login gate.
_PUBLIC_PATHS = ["/", "/areas", "/sell"]


@app.get("/robots.txt")
def robots_txt():
    body = (
        "User-agent: *\n"
        "Allow: /\n"
        "Disallow: /leads\n"
        "Disallow: /admin\n"
        "Disallow: /api/\n"
        f"Sitemap: {SEO_BASE}/sitemap.xml\n"
    )
    return Response(body, media_type="text/plain")


import time as _time
_SITEMAP_CACHE: dict[str, object] = {"xml": None, "at": 0.0}
_SITEMAP_TTL = 3600  # 1h — the catalog rarely changes and crawlers refetch often


def _build_sitemap() -> str:
    urls = "".join(
        f"<url><loc>{SEO_BASE}{p}</loc>"
        f"<changefreq>daily</changefreq>"
        f"<priority>1.0</priority></url>"
        for p in _PUBLIC_PATHS
    )
    try:
        deep = seo.sitemap_urls()
    except Exception:
        deep = []
    urls += "".join(
        f"<url><loc>{loc}</loc><changefreq>{cf}</changefreq><priority>0.7</priority></url>"
        for loc, cf in deep
    )
    return ('<?xml version="1.0" encoding="UTF-8"?>'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            f"{urls}</urlset>")


@app.get("/sitemap.xml")
def sitemap_xml():
    # Cache the rendered XML so Google's fetch is fast + reliable (building it
    # pulls ~1000 rows from Supabase, which can be slow enough to trip a
    # "temporary processing error" on every fetch).
    now = _time.time()
    xml = _SITEMAP_CACHE["xml"]
    if not xml or now - float(_SITEMAP_CACHE["at"]) > _SITEMAP_TTL:
        xml = _build_sitemap()
        _SITEMAP_CACHE["xml"], _SITEMAP_CACHE["at"] = xml, now
    return Response(xml, media_type="application/xml",
                    headers={"Cache-Control": "public, max-age=3600"})


# ---------------------------------------------------------------------------
# Brand icons at stable root URLs. Google looks for /favicon.ico at the site
# root to show the site's icon next to the search result, so it must be a real
# crawlable file (a data: URI is ignored). Also serves the PWA manifest.
# ---------------------------------------------------------------------------
@app.get("/favicon.ico")
def favicon():
    return FileResponse(config.FRONTEND_DIR / "assets" / "favicon.ico",
                        media_type="image/x-icon")


@app.get("/apple-touch-icon.png")
@app.get("/apple-touch-icon-precomposed.png")
def apple_touch_icon():
    return FileResponse(config.FRONTEND_DIR / "assets" / "apple-touch-icon.png",
                        media_type="image/png")


@app.get("/site.webmanifest")
def webmanifest():
    return FileResponse(config.FRONTEND_DIR / "site.webmanifest",
                        media_type="application/manifest+json")


@app.get("/api/health")
def health():
    provider = config.LLM_PROVIDER
    reachable = False
    detail = ""
    if provider == "mock":
        detail = "Preview mode: no AI engine — replies are templated but use real listings."
    else:
        try:
            client = llm.get_client()
            reachable = bool(getattr(client, "available", lambda: False)())
            if not reachable and provider == "ollama":
                detail = "Ollama isn't running yet — start it (see README) for full AI chat."
        except llm.LLMUnavailable as exc:
            detail = str(exc)
    mode = "ai" if (provider != "mock" and reachable) else "template"
    return {
        "provider": provider,
        "reachable": reachable,
        "mode": mode,
        "brand": config.BRAND_NAME,
        "broker": config.BROKER_NAME,
        "listings": len(listings_mod.load()),
        "detail": detail,
    }


@app.post("/api/chat")
async def chat(req: Request):
    body = await req.json()
    session_id = body.get("session_id", "default")
    message = (body.get("message") or "").strip()
    if not message:
        return JSONResponse({"error": "empty message"}, status_code=400)
    session = SESSIONS.setdefault(session_id, {})
    history = body.get("history")
    if not isinstance(history, list):
        history = None
    coach = body.get("mode") == "broker"
    token = _bearer(req) if coach else None
    q = ai_quota.consume(token) if coach else None
    if ai_quota.blocked(q):
        lang = _msg_lang(message)
        return {"reply": ai_quota.limit_text(q, lang), "language": lang, "mode": "limit",
                "requirements": {}, "recommendation": None, "matches": [], "ai_left": 0}
    if not coach and broker.public_chat_capped(history):
        lang = _msg_lang(message)
        return {"reply": broker.cap_reply(lang, message), "language": lang, "mode": "cap",
                "requirements": {}, "recommendation": None, "matches": []}
    out = broker.handle_turn(session, message, client_history=history, coach=coach, user_token=token)
    out["ai_left"] = ai_quota.left(q)
    return out


def _bearer(req: Request) -> str | None:
    """The signed-in user's Supabase JWT (sent by the site in broker mode)."""
    h = req.headers.get("authorization") or ""
    return h[7:].strip() if h.lower().startswith("bearer ") and len(h) > 20 else None


def _msg_lang(text: str) -> str:
    return "ar" if any("؀" <= ch <= "ۿ" for ch in text) else "en"


def _quota_429(q: dict, lang: str = "ar"):
    return JSONResponse({"error": "ai_limit", "detail": ai_quota.limit_text(q, lang), "ai_left": 0},
                        status_code=429)


@app.post("/api/chat/stream")
async def chat_stream(req: Request):
    """Streaming version of /api/chat — emits newline-delimited JSON events
    ({type: meta|token|done}) so the reply appears word-by-word."""
    body = await req.json()
    session_id = body.get("session_id", "default")
    message = (body.get("message") or "").strip()
    if not message:
        return JSONResponse({"error": "empty message"}, status_code=400)
    session = SESSIONS.setdefault(session_id, {})
    history = body.get("history")
    if not isinstance(history, list):
        history = None
    coach = body.get("mode") == "broker"
    token = _bearer(req) if coach else None
    q = ai_quota.consume(token) if coach else None

    def gen():
        capped = not coach and broker.public_chat_capped(history)
        if ai_quota.blocked(q) or capped:
            lang = _msg_lang(message)
            text = broker.cap_reply(lang, message) if capped else ai_quota.limit_text(q, lang)
            for evt in ({"type": "meta", "language": lang},
                        {"type": "token", "text": text},
                        {"type": "done", "language": lang, "mode": "cap" if capped else "limit",
                         "requirements": {}, "recommendation": None, "matches": [],
                         **({} if capped else {"ai_left": 0})}):
                yield _json.dumps(evt, ensure_ascii=False) + "\n"
            return
        for evt in broker.handle_turn_stream(session, message, client_history=history, coach=coach,
                                             user_token=token):
            if evt.get("type") == "done":
                evt["ai_left"] = ai_quota.left(q)
            yield _json.dumps(evt, ensure_ascii=False) + "\n"

    return StreamingResponse(gen(), media_type="application/x-ndjson",
                             headers={"X-Accel-Buffering": "no",
                                      "Cache-Control": "no-cache"})


@app.post("/api/estimate")
async def estimate(req: Request):
    """Resale price estimate for a unit from comparable catalog units."""
    body = await req.json()
    try:
        size = float(body.get("size") or 0)
    except (TypeError, ValueError):
        size = 0
    return valuation.estimate(
        area=(body.get("area") or "").strip() or None,
        type_=(body.get("type") or "").strip() or None,
        size=size,
        finishing=(body.get("finishing") or "").strip() or None,
    )


@app.post("/api/offer")
async def offer(req: Request):
    """AI-written selling advantages for a broker's PDF offer (grounded in the
    real unit facts the client sends). Returns {advantages: [...]}"""
    body = await req.json()
    unit = body.get("unit") or {}
    language = "ar" if (body.get("language") or "ar").startswith("ar") else "en"
    try:
        adv = broker.offer_advantages(unit, language)
    except Exception:
        adv = []
    return {"advantages": adv}


@app.post("/api/parse-client")
async def parse_client(req: Request):
    """Voice → structured CRM fields: the broker speaks, the browser transcribes,
    and this turns the Arabic sentence into client fields to fill/merge the form."""
    body = await req.json()
    text = (body.get("text") or "").strip()
    if not text:
        return {"fields": {}}
    q = ai_quota.consume(_bearer(req), "voice_client")
    if ai_quota.blocked(q):
        return _quota_429(q, _msg_lang(text))
    try:
        fields = broker.parse_client(text)
    except Exception:
        fields = {}
    return {"fields": fields}


@app.post("/api/crm/assistant")
async def crm_assistant(req: Request):
    """Voice → structured CRM COMMAND. The broker speaks any CRM task ('add a
    client', 'move Ahmed to negotiation', 'schedule a viewing tomorrow', 'add an
    owner'…); this returns {intent, params, say} and the browser executes it with
    the broker's own Supabase JWT (so RLS applies). No data is written here."""
    body = await req.json()
    text = (body.get("text") or "").strip()
    if not text:
        return {"intent": "unknown", "params": {}, "say": ""}
    q = ai_quota.consume(_bearer(req), "voice_cmd")
    if ai_quota.blocked(q):
        return {"intent": "unknown", "params": {}, "say": ai_quota.limit_text(q, _msg_lang(text)), "ai_left": 0}
    try:
        return broker.parse_command(text)
    except Exception:
        return {"intent": "unknown", "params": {}, "say": ""}


@app.get("/sw.js")
def service_worker():
    """The push service worker. Must be served from root so its scope is the
    whole site (the browser refuses a wider scope than the script's path)."""
    return FileResponse(
        config.FRONTEND_DIR / "sw.js",
        media_type="application/javascript",
        headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"},
    )


@app.get("/api/push/config")
def push_config():
    """Public VAPID key the browser needs to subscribe. Safe to expose."""
    return {"publicKey": config.VAPID_PUBLIC_KEY, "enabled": push.enabled()}


@app.post("/api/push/run-followups")
async def push_run_followups(req: Request):
    """Daily reminder fan-out. Guarded by PUSH_CRON_TOKEN (the scheduler sends
    it as ?token= or the X-Push-Token header) so only our cron can trigger it."""
    token = req.query_params.get("token") or req.headers.get("x-push-token") or ""
    if not config.PUSH_CRON_TOKEN or token != config.PUSH_CRON_TOKEN:
        raise HTTPException(status_code=403, detail="forbidden")
    return push.run_followups()


@app.post("/api/notifications/push")
async def notifications_push():
    """Push queued notification-centre items (viewing requests, confirmations,
    reminders…) to users' devices. Called by pg_cron every 2 minutes; it only
    delivers what the database already queued, so it needs no secret."""
    return await run_in_threadpool(push.run_notifications)


@app.get("/api/appointments/ical/{token}.ics")
def appointments_ical(token: str):
    """A broker's private calendar feed (Google Calendar / iPhone 'subscribe by
    URL'). The random token in the URL is the secret; the broker can reset it."""
    import datetime as _dt
    import requests
    if not re.fullmatch(r"[0-9a-f-]{36}", token):
        return Response(status_code=404)
    try:
        r = requests.post(config.SUPABASE_URL.rstrip("/") + "/rest/v1/rpc/appt_ical", timeout=10,
                          headers={"apikey": config.SUPABASE_KEY, "Authorization": f"Bearer {config.SUPABASE_KEY}",
                                   "Content-Type": "application/json"}, json={"p_token": token})
        rows = r.json() if r.ok else []
    except Exception:
        rows = []

    def ts(v: str) -> str:
        return _dt.datetime.fromisoformat(v.replace("Z", "+00:00")).astimezone(_dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    def esc(v: Any) -> str:
        return str(v or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")

    status_ar = {"pending": "مستني تأكيدك", "confirmed": "مؤكد", "completed": "تمت"}
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Homzy//Appointments//AR", "CALSCALE:GREGORIAN",
             "X-WR-CALNAME:Homzy — المعاينات", "X-WR-TIMEZONE:Africa/Cairo"]
    for a in rows if isinstance(rows, list) else []:
        desc = f"العميل: {a.get('client')} — {a.get('phone')}\\nالحالة: {status_ar.get(a.get('status'), a.get('status'))}"
        if a.get("video_url"):
            desc += f"\\nلينك الفيديو: {a['video_url']}"
        desc += f"\\nhttps://homzy-ai.com/appointments?id={a['id']}"
        lines += ["BEGIN:VEVENT", f"UID:{a['id']}@homzy-ai.com", f"DTSTAMP:{ts(a['updated_at'])}",
                  f"DTSTART:{ts(a['starts_at'])}", f"DTEND:{ts(a['ends_at'])}",
                  f"SUMMARY:{esc(('🎥 ' if a.get('kind') == 'video' else '🏠 ') + 'معاينة: ' + str(a.get('title') or ''))}"
                  + (" (مستني تأكيد)" if a.get("status") == "pending" else ""),
                  f"LOCATION:{esc(a.get('video_url') or a.get('location'))}", f"DESCRIPTION:{desc}",
                  "STATUS:" + ("TENTATIVE" if a.get("status") == "pending" else "CONFIRMED"), "END:VEVENT"]
    lines.append("END:VCALENDAR")
    return Response("\r\n".join(lines) + "\r\n", media_type="text/calendar; charset=utf-8",
                    headers={"Cache-Control": "no-store"})


@app.get("/appointments")
def appointments_page():
    """CRM — viewing appointments: requests, calendar, settings."""
    return FileResponse(config.FRONTEND_DIR / "appointments.html")


@app.get("/my-bookings")
def my_bookings_page():
    """Client — my viewing bookings."""
    return FileResponse(config.FRONTEND_DIR / "my-bookings.html")


@app.get("/owner-report/{token}")
def owner_report_page(token: str):
    """Private per-listing report a broker sends the property owner (secret link)."""
    return FileResponse(config.FRONTEND_DIR / "owner-report.html",
                        headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex"})


@app.get("/broker/{bid}")
def broker_page(bid: str):
    """Public broker profile: rating, completed viewings, active listings."""
    try:
        page = seo.render_broker(bid)
    except Exception:
        page = None
    if not page:
        return HTMLResponse(_not_found_html(), status_code=404)
    return HTMLResponse(page, headers=_EDGE_CACHE_PAGE)


@app.post("/api/stays/cron")
async def stays_cron(req: Request):
    """Daily Homzy Stays maintenance: complete past-checkout bookings and publish
    reviews whose window expired. Guarded by PUSH_CRON_TOKEN; the scheduler (n8n)
    sends it as ?token=. The RPCs are secret-gated with the same shared token."""
    token = req.query_params.get("token") or req.headers.get("x-push-token") or ""
    if not config.PUSH_CRON_TOKEN or token != config.PUSH_CRON_TOKEN:
        raise HTTPException(status_code=403, detail="forbidden")
    import requests

    hdr = {"apikey": config.SUPABASE_KEY,
           "Authorization": "Bearer " + config.SUPABASE_KEY,
           "Content-Type": "application/json"}
    out: dict[str, Any] = {}
    for fn in ("stay_complete_due_bookings", "stay_publish_expired_reviews"):
        try:
            r = requests.post(
                config.SUPABASE_URL.rstrip("/") + "/rest/v1/rpc/" + fn,
                headers=hdr, json={"p_key": config.PUSH_CRON_TOKEN}, timeout=25,
            )
            out[fn] = r.json() if r.ok else {"error": r.status_code, "detail": r.text[:200]}
        except Exception as exc:  # pragma: no cover
            out[fn] = {"error": str(exc)}
    return {"ok": True, "results": out}


@app.post("/api/crm/ai/lead")
async def crm_ai_lead(req: Request):
    """HOMZY OS Phase 9 — AI lead intelligence. Body: {token, lead_id}. The lead
    and its activity are read with the BROKER'S OWN Supabase JWT so RLS applies
    (a broker can only analyse a lead they own). Read-only: returns a summary,
    next-best-action, a suggested WhatsApp draft, win-probability and priority.
    Never sends messages or writes data. Falls back to a deterministic heuristic
    when no AI engine is configured."""
    body = await req.json()
    if not isinstance(body, dict):
        raise HTTPException(422, "Expected a JSON object")
    token = body.get("token") if isinstance(body.get("token"), str) else None
    q = await run_in_threadpool(ai_quota.consume, token, "lead_ai")
    if ai_quota.blocked(q):
        return _quota_429(q)
    return await run_in_threadpool(legacy_lead_analysis, token, body.get("lead_id"))


@app.get("/api/wa/webhook")
async def wa_webhook_verify(req: Request):
    """Meta WhatsApp Cloud API webhook verification handshake (GET)."""
    q = req.query_params
    code, body = whatsapp.verify_webhook(
        q.get("hub.mode", ""), q.get("hub.verify_token", ""), q.get("hub.challenge", ""))
    return PlainTextResponse(body, status_code=code)


@app.post("/api/wa/webhook")
async def wa_webhook_inbound(req: Request):
    """Inbound WhatsApp messages from Meta → matched to a lead + logged. Always
    200 so Meta does not retry-storm; parsing errors are swallowed inside."""
    try:
        payload = await req.json()
    except Exception:
        payload = {}
    return whatsapp.handle_inbound(payload)


@app.post("/api/wa/send")
async def wa_send(req: Request):
    """Send an outbound WhatsApp message on the broker's behalf. Body:
    {token, lead_id?, to, text}. Returns not_configured until WA creds are set."""
    body = await req.json()
    return whatsapp.send(body.get("token") or "", body.get("lead_id"),
                         body.get("to") or "", body.get("text") or "")


@app.get("/api/wa/config")
def wa_config():
    return {"enabled": whatsapp.configured()}


@app.get("/api/pay/config")
def pay_config():
    return {"enabled": payments.enabled(), "provider": config.PAYMENT_PROVIDER,
            "public_key": config.PAYMOB_PUBLIC_KEY}


@app.post("/api/pay/create")
async def pay_create(req: Request):
    """Create a Paymob checkout for a booking / subscription / wallet top-up.
    Amount is computed server-side from the user's own data — never trusted."""
    body = await req.json()
    return payments.create_payment(body.get("token") or "", body.get("kind") or "",
                                   body.get("ref") or {})


@app.post("/api/pay/webhook")
async def pay_webhook(req: Request):
    """Paymob transaction callback. HMAC-verified, then settles the intent."""
    try:
        payload = await req.json()
    except Exception:
        payload = {}
    hm = (req.query_params.get("hmac")
          or (payload.get("hmac") if isinstance(payload, dict) else "") or "")
    return payments.handle_webhook(payload, hm)


@app.api_route("/api/pay/easykash/callback", methods=["GET", "POST"])
async def pay_easykash_callback(req: Request):
    """EasyKash Callback URL (paste it in EasyKash › Settings › Integration Settings).
    EasyKash calls it only for PAID payments. The docs don't fix the method or body
    format, so JSON, form and query fields are all accepted; a bare GET answers 200
    so the dashboard can check the URL. Settles only after signature + inquiry checks."""
    fields: dict = dict(req.query_params)
    if req.method == "POST":
        try:
            body = await req.json()
            if isinstance(body, dict):
                fields.update(body)
        except Exception:
            try:
                form = await req.form()
                fields.update({k: v for k, v in form.items()})
            except Exception:
                pass
    res = await run_in_threadpool(payments.handle_easykash_callback, fields)
    return JSONResponse(res, status_code=200 if res.get("ok") or res.get("ping") else 400)


@app.post("/api/pay/easykash/verify")
async def pay_easykash_verify(req: Request):
    """The return page asks the server to check a payment with EasyKash's inquiry API
    (a safety net when the callback is late). Settles only if EasyKash says PAID."""
    try:
        body = await req.json()
    except Exception:
        body = {}
    ref = (body or {}).get("ref") or ""
    return await run_in_threadpool(payments.easykash_confirm_and_settle, str(ref))


@app.get("/pay/return")
def pay_return_page():
    """Landing page after Paymob redirects the browser back."""
    return FileResponse(config.FRONTEND_DIR / "pay-return.html")


@app.post("/api/lead-contact")
async def lead_contact(req: Request):
    """A signed-in client asked a sales rep to contact them. Emails the operator
    with the client's REGISTERED name + phone (read server-side, not trusted from
    the browser). Best-effort: the lead is also recorded client-side (web_leads)."""
    body = await req.json()
    token = (body.get("token") or "").strip()
    return notify.handle_lead_contact(
        token, body.get("context") or "", body.get("message") or "",
        body.get("lang") or "ar",
    )


@app.post("/api/welcome-email")
def welcome_email(req: Request):
    """Send the new user's welcome email (once ever; the DB claim guarantees it)."""
    return notify.handle_welcome(_bearer(req) or "")


@app.get("/api/otp/config")
def otp_config():
    """Whether phone verification is switched on (WhatsApp credentials set)."""
    return {"enabled": otp.enabled()}


@app.post("/api/otp/send")
async def otp_send(req: Request):
    """Send a 6-digit verification code to an Egyptian mobile on WhatsApp."""
    body = await req.json()
    ip = (req.headers.get("x-forwarded-for") or (req.client.host if req.client else "") or "").split(",")[0].strip()
    return await run_in_threadpool(otp.send_code, str(body.get("phone") or ""), body.get("lang") or "ar", ip)


@app.post("/api/reset")
async def reset(req: Request):
    body = await req.json()
    SESSIONS.pop(body.get("session_id", "default"), None)
    return {"ok": True}


# --------------------------------------------------------------------------
# Phase 2 — listings admin panel
#
# CRUD over data/listings.json. Writes are gated by an optional ADMIN_TOKEN
# (sent as the X-Admin-Token header); when it's blank the panel is open, which
# is fine for local single-user use.
# --------------------------------------------------------------------------
@app.get("/admin")
def admin_page():
    return FileResponse(config.FRONTEND_DIR / "admin.html")


# Homzy Stays admin — one page, tab chosen from the path. Access is enforced by
# RLS (is_admin) on the data itself; non-admins simply see empty lists.
@app.get("/admin/stays")
@app.get("/admin/stays/properties")
@app.get("/admin/stays/bookings")
@app.get("/admin/stays/hosts")
@app.get("/admin/stays/reviews")
@app.get("/admin/stays/verifications")
@app.get("/admin/stays/disputes")
@app.get("/admin/stays/reports")
@app.get("/admin/stays/settings")
def admin_stays_page():
    return FileResponse(config.FRONTEND_DIR / "admin-stays.html")


@app.get("/admin/payments")
def admin_payments_page():
    """Manual (InstaPay / wallet / bank) payment review — data is admin-only via RPC."""
    return FileResponse(config.FRONTEND_DIR / "admin-payments.html")


def _require_admin(token: str | None) -> None:
    if config.ADMIN_TOKEN:
        if token != config.ADMIN_TOKEN:
            raise HTTPException(status_code=401, detail="Invalid or missing admin token")
        return
    # No token configured. Open locally (single-user dev), but FAIL CLOSED on a
    # public host so an unconfigured deployment never exposes the inventory.
    if config.IS_HOSTED:
        raise HTTPException(
            status_code=403,
            detail="Admin panel is disabled on this deployment. Set ADMIN_TOKEN to enable it.",
        )


@app.get("/api/listings")
def list_listings(x_admin_token: str | None = Header(default=None)):
    """Full records — the admin panel needs every field to edit them.

    Protected: on a public host this requires the admin token, so the internal
    dashboard and inventory are never readable from the open URL.
    """
    _require_admin(x_admin_token)
    return {"listings": listings_mod.load(), "auth_required": bool(config.ADMIN_TOKEN)}


@app.post("/api/listings")
async def create_listing(req: Request, x_admin_token: str | None = Header(default=None)):
    _require_admin(x_admin_token)
    try:
        return listings_mod.add(await req.json())
    except listings_mod.ListingError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.put("/api/listings/{listing_id}")
async def edit_listing(listing_id: str, req: Request,
                       x_admin_token: str | None = Header(default=None)):
    _require_admin(x_admin_token)
    try:
        return listings_mod.update(listing_id, await req.json())
    except listings_mod.ListingError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.delete("/api/listings/{listing_id}")
def remove_listing(listing_id: str, x_admin_token: str | None = Header(default=None)):
    _require_admin(x_admin_token)
    try:
        listings_mod.delete(listing_id)
    except listings_mod.ListingError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {"ok": True}
