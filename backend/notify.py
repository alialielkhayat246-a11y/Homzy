"""Lead notifications — email Ali when a client asks a sales rep to contact them.

The client's identity (name + phone) is taken from their REGISTERED profile
server-side (verified via their Supabase session), not trusted from the browser.
Email is best-effort: if SMTP isn't configured the lead is still recorded and
shows up in /inbox — the email is an extra.
"""
from __future__ import annotations

from typing import Any

from . import config


def verify_user(token: str) -> dict[str, Any] | None:
    """Confirm the Supabase access token and return the auth user (id, email)."""
    if not token or not config.SUPABASE_URL or not config.SUPABASE_KEY:
        return None
    import requests

    try:
        r = requests.get(
            config.SUPABASE_URL.rstrip("/") + "/auth/v1/user",
            headers={"apikey": config.SUPABASE_KEY, "Authorization": "Bearer " + token},
            timeout=10,
        )
        if r.status_code != 200:
            return None
        return r.json()
    except Exception:
        return None


def get_profile(uid: str, token: str) -> dict[str, Any]:
    """Read the user's own profile (RLS lets them read their own row)."""
    try:
        import requests

        r = requests.get(
            config.SUPABASE_URL.rstrip("/") + "/rest/v1/profiles",
            params={"id": "eq." + uid, "select": "full_name,phone,email", "limit": "1"},
            headers={"apikey": config.SUPABASE_KEY, "Authorization": "Bearer " + token},
            timeout=10,
        )
        rows = r.json() if r.ok else []
        return rows[0] if rows else {}
    except Exception:
        return {}


def email_configured() -> bool:
    return bool(config.SMTP_HOST and config.SMTP_USER and config.SMTP_PASS
                and config.LEAD_NOTIFY_TO)


def send_lead_email(name: str, phone: str, email: str, context: str,
                    message: str, lang: str) -> bool:
    """Send the lead alert to the operator. Returns True if actually sent."""
    if not email_configured():
        return False
    from email.message import EmailMessage
    from email.utils import formataddr

    subject = f"🔔 عميل طلب تواصل — {name or 'بدون اسم'}"
    lines = [
        "عميل من موقع Homzy طلب إن حد من المبيعات يتواصل معاه:",
        "",
        f"الاسم: {name or '-'}",
        f"الموبايل: {phone or '-'}",
        f"الإيميل: {email or '-'}",
    ]
    if context:
        lines.append(f"مهتم بـ: {context}")
    if message:
        lines.append(f"آخر رسالة: {message}")
    lines += ["", "— تنبيه تلقائي من مستشار Homzy"]
    body = "\n".join(lines)

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = formataddr(("Homzy", config.LEAD_NOTIFY_FROM or config.SMTP_USER))
    msg["To"] = config.LEAD_NOTIFY_TO
    if phone:
        msg["Reply-To"] = email or config.LEAD_NOTIFY_FROM or config.SMTP_USER
    msg.set_content(body)
    return _smtp_send(msg)


def _smtp_send(msg) -> bool:
    """Send one EmailMessage through the configured SMTP account."""
    import smtplib
    import ssl

    try:
        ctx = ssl.create_default_context()
        if config.SMTP_PORT == 465:
            with smtplib.SMTP_SSL(config.SMTP_HOST, config.SMTP_PORT, context=ctx, timeout=20) as s:
                s.login(config.SMTP_USER, config.SMTP_PASS)
                s.send_message(msg)
        else:
            with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=20) as s:
                s.starttls(context=ctx)
                s.login(config.SMTP_USER, config.SMTP_PASS)
                s.send_message(msg)
        return True
    except Exception:
        return False


# ---------------------------------------------------------------- welcome email
SITE = "https://homzy-ai.com"

_WELCOME = {
    "user": {
        "lead": "Homzy هيساعدك تلاقي بيتك بسهولة — من غير لف ومن غير مكالمات كتير.",
        "points": [
            ("💬", "المستشار الذكي", "قوله ميزانيتك والمنطقة اللي بتحبها، ويرشّحلك وحدات حقيقية بأسعارها."),
            ("🏙️", "المشاريع والأسعار", "تصفّح المشاريع والمطورين وأنظمة السداد في مكان واحد."),
            ("📅", "احجز معاينة", "لما تلاقي اللي يعجبك، احجز معاد معاينة في ثواني."),
        ],
        "cta": "ابدأ مع المستشار",
        "url": SITE + "/app",
    },
    "broker": {
        "lead": "أهلاً بيك في مجتمع بروكرز Homzy — كل أدوات شغلك في مكان واحد.",
        "points": [
            ("🏠", "إعلاناتك", "انشر وحداتك وخليها توصل لعملاء بيدوّروا فعلاً."),
            ("📇", "CRM لعملائك", "تابع العملاء والصفقات والمهام والمعاينات من غير ما حاجة تقع منك."),
            ("🤝", "مجتمع البروكرز", "طلبات ووحدات من بروكرز تانيين، وتعاون على الصفقات."),
        ],
        "cta": "ادخل على حسابك",
        "url": SITE + "/my-listings",
    },
}


def welcome_email_html(name: str, role: str) -> tuple[str, str, str]:
    """Return (subject, html, plain text) of the Arabic welcome email."""
    w = _WELCOME["broker" if role == "broker" else "user"]
    first = (name or "").strip().split(" ")[0] if name else ""
    hello = f"أهلاً {first} 👋" if first else "أهلاً بيك 👋"
    subject = "أهلاً بيك في Homzy 🏡"
    rows = "".join(
        f'<tr><td style="padding:10px 0;vertical-align:top;font-size:22px;width:40px">{ic}</td>'
        f'<td style="padding:10px 0"><b style="color:#0D1B2A">{t}</b><br>'
        f'<span style="color:#4b5563;font-size:14px">{d}</span></td></tr>'
        for ic, t, d in w["points"]
    )
    html = f"""<div dir="rtl" style="background:#f4f6fb;padding:24px 12px">
<div style="font-family:Tahoma,Arial,sans-serif;max-width:540px;margin:0 auto;background:#ffffff;border-radius:16px;overflow:hidden;text-align:right;line-height:1.8;color:#0D1B2A">
  <div style="background:#0D1B2A;padding:22px 24px;color:#ffffff;font-size:22px;font-weight:bold">Homzy</div>
  <div style="padding:26px 24px">
    <h2 style="margin:0 0 8px;color:#2563EB">{hello}</h2>
    <p style="margin:0 0 14px">{w["lead"]}</p>
    <table role="presentation" style="width:100%;border-collapse:collapse">{rows}</table>
    <p style="text-align:center;margin:26px 0 8px">
      <a href="{w["url"]}" style="background:#2563EB;color:#ffffff;padding:13px 34px;border-radius:12px;text-decoration:none;font-weight:bold;display:inline-block">{w["cta"]}</a>
    </p>
  </div>
  <div style="border-top:1px solid #e5e7eb;padding:14px 24px;font-size:12px;color:#9ca3af">
    وصلتك الرسالة دي لأنك عملت حساب على Homzy. محتاج مساعدة؟ رُد على الإيميل ده وهنرد عليك.<br>
    Homzy — سمسارك الذكي · <a href="{SITE}" style="color:#9ca3af">homzy-ai.com</a>
  </div>
</div></div>"""
    text = "\n".join(
        [hello, "", w["lead"], ""]
        + [f"- {t}: {d}" for _, t, d in w["points"]]
        + ["", f'{w["cta"]}: {w["url"]}', "", "Homzy — homzy-ai.com"]
    )
    return subject, html, text


def send_welcome_email(to: str, name: str, role: str) -> bool:
    if not (config.SMTP_HOST and config.SMTP_USER and config.SMTP_PASS and to):
        return False
    from email.message import EmailMessage
    from email.utils import formataddr

    subject, html, text = welcome_email_html(name, role)
    sender = config.LEAD_NOTIFY_FROM or config.SMTP_USER
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = formataddr(("Homzy", sender))
    msg["To"] = to
    msg["Reply-To"] = sender
    msg.set_content(text)
    msg.add_alternative(html, subtype="html")
    return _smtp_send(msg)


def _rpc(fn: str, token: str) -> Any:
    import requests

    r = requests.post(
        config.SUPABASE_URL.rstrip("/") + "/rest/v1/rpc/" + fn,
        headers={"apikey": config.SUPABASE_KEY, "Authorization": "Bearer " + token,
                 "Content-Type": "application/json"},
        json={}, timeout=10,
    )
    return r.json() if r.ok and r.content else None


def handle_welcome(token: str) -> dict[str, Any]:
    """Send the signed-in user's welcome email — once ever (claimed in the DB).
    Legacy phone accounts (p20…@homzy.app) have no real inbox and are skipped."""
    if not token or not config.SUPABASE_URL:
        return {"ok": False, "error": "not_authenticated"}
    try:
        claim = _rpc("claim_welcome_email", token) or {}
    except Exception:
        return {"ok": False, "error": "claim_failed"}
    if not claim.get("ok"):
        return {"ok": False, "error": claim.get("error") or "not_eligible"}
    to = (claim.get("email") or "").strip()
    if not to or to.lower().endswith("@homzy.app"):
        return {"ok": True, "sent": False, "reason": "no_inbox"}
    sent = send_welcome_email(to, claim.get("name") or "", claim.get("role") or "user")
    if not sent:
        try:
            _rpc("release_welcome_email", token)
        except Exception:
            pass
    return {"ok": True, "sent": sent}


def handle_lead_contact(token: str, context: str, message: str, lang: str) -> dict[str, Any]:
    """Verify the client, pull their registered name/phone, and email the operator."""
    user = verify_user(token)
    if not user or not user.get("id"):
        return {"ok": False, "error": "not_authenticated"}
    prof = get_profile(user["id"], token)
    name = (prof.get("full_name") or "").strip()
    phone = (prof.get("phone") or "").strip()
    email = (prof.get("email") or user.get("email") or "").strip()
    sent = send_lead_email(name, phone, email, context or "", message or "", lang or "ar")
    return {"ok": True, "emailed": sent, "name": name, "phone": phone}
