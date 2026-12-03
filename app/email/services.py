import hashlib
import hmac
import html
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from flask import current_app

from app.core.audit import log_audit
from app.core.security import validate_email
from app.email.models import EMAIL_LOG_STATUSES, EmailLog, EmailTemplate
from app.email.seed import seed_system_email_templates
from app.email.templates import (
    body_preview,
    build_template_context,
    render_template_text,
    validate_template_variables,
)
from app.extensions import db
from app.leads.models import Activity, Lead
from app.leads.services import LeadService, get_lead_for_org
from app.users.models import Organization, User

MAX_SUBJECT_LEN = 255
SCRIPT_TAG_RE = re.compile(r"<script\b[^>]*>.*?</script>", re.IGNORECASE | re.DOTALL)
EVENT_HANDLER_RE = re.compile(r"\s+on\w+\s*=", re.IGNORECASE)
JAVASCRIPT_URL_RE = re.compile(r"javascript:", re.IGNORECASE)


class EmailServiceError(Exception):
    def __init__(self, message: str, code: str = "email_error"):
        self.message = message
        self.code = code
        super().__init__(message)


def email_sending_enabled() -> bool:
    return bool(current_app.config.get("EMAIL_SENDING_ENABLED"))


def _check_daily_send_limit(organization_id: int) -> None:
    """Guard against a misbehaving automation/sequence flooding one
    organization's recipients (and Mailgun reputation) with mail."""
    limit = current_app.config.get("EMAIL_DAILY_LIMIT_PER_ORG") or 0
    if limit <= 0:
        return
    from datetime import timedelta

    day_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    sent_today = EmailLog.query.filter(
        EmailLog.organization_id == organization_id,
        EmailLog.sent_at.isnot(None),
        EmailLog.sent_at >= day_start,
        EmailLog.sent_at < day_start + timedelta(days=1),
    ).count()
    if sent_today >= limit:
        raise EmailServiceError(
            "Daily email sending limit reached for this organization.",
            "rate_limited",
        )


def sanitize_html_body(html_body: str | None) -> str:
    if not html_body:
        return ""
    cleaned = SCRIPT_TAG_RE.sub("", html_body)
    cleaned = EVENT_HANDLER_RE.sub(" disabled=", cleaned)
    cleaned = JAVASCRIPT_URL_RE.sub("", cleaned)
    return cleaned


def html_to_plaintext(html_body: str | None) -> str:
    if not html_body:
        return ""
    text = re.sub(r"<br\s*/?>", "\n", html_body, flags=re.IGNORECASE)
    text = re.sub(r"</p>", "\n\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _append_privacy_footer(
    body_html: str | None,
    body_text: str | None,
    *,
    organization_id: int,
) -> tuple[str, str]:
    from app.gdpr.settings import get_privacy_settings

    settings = get_privacy_settings(organization_id)
    url = (settings.privacy_policy_url or "").strip()
    if not url:
        return body_html or "", body_text or ""
    html_footer = (
        f'<p style="font-size:12px;color:#666;margin-top:16px;">'
        f'<a href="{html.escape(url)}">Tietosuojaseloste</a></p>'
    )
    text_footer = f"\n\nTietosuojaseloste: {url}"
    html_body = (body_html or "").strip()
    text = (body_text or "").strip()
    return html_body + html_footer, (text + text_footer) if text else text_footer.strip()


def plaintext_to_html(text: str | None) -> str:
    if not text:
        return "<p></p>"
    escaped = html.escape(text)
    paragraphs = [f"<p>{p.replace(chr(10), '<br>')}</p>" for p in escaped.split("\n\n") if p.strip()]
    return "\n".join(paragraphs) if paragraphs else f"<p>{escaped}</p>"


def _safe_mailgun_error(exc: Exception) -> str:
    msg = str(exc)
    if msg in ("Mailgun HTTP 401", "Unauthorized") or msg.startswith("HTTP Error 401"):
        return "Email provider authentication failed (check MAILGUN_API_KEY and region)."
    if msg in ("Mailgun HTTP 403", "Forbidden") or msg.startswith("HTTP Error 403"):
        return "Email provider refused the message (Mailgun 403)."
    if "timeout" in msg.lower() or "timed out" in msg.lower():
        return "Email provider request timed out."
    if isinstance(exc, (urllib.error.URLError, ConnectionError, OSError)) or msg.startswith("<urlopen error"):
        # no network / DNS / proxy: the raw "<urlopen error ...>" means nothing to a user
        return "Email provider could not be reached."
    if len(msg) > 500:
        return msg[:500]
    return msg or "Email send failed."


def _own_address_allowed(organization: Organization, address: str) -> bool:
    """The organization's own From address is used only when its domain is
    the organization's Mailgun-verified sending domain (or that domain's
    parent, e.g. mg.yritys.fi -> yritys.fi). Anything else would be sent from
    the platform's account under somebody else's name and fail DMARC."""
    domain = (organization.mailgun_domain or "").strip().lower()
    if not domain or organization.mailgun_domain_verified_at is None:
        return False
    addr_domain = address.rpartition("@")[2].lower()
    return bool(addr_domain) and (domain == addr_domain or domain.endswith("." + addr_domain))


def organization_reply_to(organization: Organization) -> str | None:
    """The organization's address as Reply-To when it cannot be the sender:
    replies still reach the customer."""
    address = (organization.email_from_email or "").strip()
    if address and validate_email(address) and not _own_address_allowed(organization, address):
        return address
    return None


def _resolve_sender(organization: Organization) -> tuple[str, str]:
    from_name = (organization.email_from_name or "").strip()
    from_email = (organization.email_from_email or "").strip()
    if from_email and validate_email(from_email) and _own_address_allowed(organization, from_email):
        name = from_name or current_app.config.get("MAILGUN_FROM_NAME", "FlowLeads")
        return name, from_email
    if from_name:
        # the customer's name with the platform address (Reply-To = their own)
        return from_name, (current_app.config.get("MAILGUN_FROM_EMAIL") or "").strip() or (
            "test@example.com" if current_app.config.get("TESTING") else ""
        )
    default_email = (current_app.config.get("MAILGUN_FROM_EMAIL") or "").strip()
    default_name = current_app.config.get("MAILGUN_FROM_NAME", "FlowLeads")
    if not default_email and current_app.config.get("TESTING"):
        default_email = "test@example.com"
        default_name = default_name or "FlowLeads Test"
    return default_name, default_email


def _resolve_sending_domain(organization: Organization) -> str | None:
    """Only use the organization's own domain once Mailgun has actually
    verified it — otherwise envelope (Mailgun domain) and From-header domain
    would mismatch, which is exactly the SPF/DKIM alignment problem this is
    meant to fix. Falls back to the shared FlowLeads domain (None → global
    MAILGUN_DOMAIN) until then."""
    domain = (organization.mailgun_domain or "").strip()
    if domain and organization.mailgun_domain_verified_at is not None:
        return domain
    return None


def _mailgun_send(
    *,
    to_email: str,
    subject: str,
    body_html: str,
    body_text: str,
    from_name: str,
    from_email: str,
    domain: str | None = None,
    reply_to: str | None = None,
    track_clicks: bool = True,
) -> tuple[bool, str | None, str | None]:
    """Send one message through Mailgun.

    track_clicks=False turns Mailgun's click tracking off for this message.
    Account mails (invites, password links) need it off: tracking rewrites the
    link to Mailgun's tracking host, which breaks it when that host has no DNS
    record or no HTTPS, and a one-time token should not pass through it."""
    api_key = current_app.config.get("MAILGUN_API_KEY")
    domain = (domain or "").strip() or current_app.config.get("MAILGUN_DOMAIN")

    if not api_key or not domain:
        current_app.logger.warning("Email not sent: MAILGUN_API_KEY or MAILGUN_DOMAIN is not set.")
        return False, None, "Email sending is not configured."

    from_header = f"{from_name} <{from_email}>"
    data = urllib.parse.urlencode(
        {
            "from": from_header,
            "to": to_email,
            "subject": subject,
            "html": body_html,
            "text": body_text,
            **({"h:Reply-To": reply_to} if reply_to else {}),
            **({} if track_clicks else {"o:tracking-clicks": "no"}),
        }
    ).encode("utf-8")

    url = f"https://api.mailgun.net/v3/{domain}/messages"
    request = urllib.request.Request(url, data=data, method="POST")
    import base64

    token = base64.b64encode(f"api:{api_key}".encode()).decode("ascii")
    request.add_header("Authorization", f"Basic {token}")

    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = json.loads(response.read().decode("utf-8"))
            message_id = payload.get("id")
            return True, message_id, None
    except urllib.error.HTTPError as exc:
        try:
            err_body = exc.read().decode("utf-8", errors="replace")
            err_json = json.loads(err_body)
            err_msg = err_json.get("message", "Mailgun request failed.")
        except (json.JSONDecodeError, ValueError):
            err_msg = f"Mailgun HTTP {exc.code}"
        error = _safe_mailgun_error(Exception(err_msg))
        current_app.logger.warning(
            "Mailgun send failed: HTTP %s domain=%s to=*@%s: %s",
            exc.code, domain, to_email.rpartition("@")[2], error,
        )
        return False, None, error
    except Exception as exc:
        error = _safe_mailgun_error(exc)
        current_app.logger.warning(
            "Mailgun send failed: domain=%s to=*@%s: %s", domain, to_email.rpartition("@")[2], error
        )
        return False, None, error


def _record_account_email(kind: str, to_email: str, result: dict) -> dict:
    """Account e-mails (invites, password resets) have no EmailLog row: put
    the outcome in the audit log so a missing invite can be traced on
    /admin/audit-log, with Mailgun's own reason."""
    log_audit(
        "account_email_sent" if result.get("success") else "account_email_failed",
        metadata={
            "kind": kind,
            "to": to_email,
            "message_id": result.get("message_id"),
            "error": (result.get("error") or "")[:300] or None,
        },
    )
    if not result.get("success"):
        current_app.logger.warning("Account e-mail %s to %s not sent: %s", kind, to_email, result.get("error"))
    return result


def _account_email(kind: str):
    def decorate(fn):
        from functools import wraps

        @wraps(fn)
        def wrapped(*args, **kwargs):
            result = fn(*args, **kwargs)
            return _record_account_email(kind, kwargs.get("to_email") or "", result)

        return wrapped

    return decorate


class EmailService:
    @staticmethod
    def send_to_lead(
        lead_id: int,
        user_id: int | None,
        subject: str,
        body_html: str | None,
        body_text: str | None,
        *,
        organization_id: int,
        actor: User | None = None,
        gdpr_legal_basis: str | None = None,
    ) -> dict:
        if not email_sending_enabled():
            raise EmailServiceError("Email sending is disabled.", "sending_disabled")

        subject = (subject or "").strip()[:MAX_SUBJECT_LEN]
        if not subject:
            raise EmailServiceError("Subject is required.", "validation_error")

        lead = get_lead_for_org(lead_id, organization_id)
        if lead.unsubscribed or lead.is_anonymized:
            raise EmailServiceError(
                "Lead cannot receive email (unsubscribed or anonymized).",
                "gdpr_blocked",
            )
        if not lead.email:
            raise EmailServiceError("Lead has no email address.", "no_email")

        _check_daily_send_limit(organization_id)

        if actor and actor.organization_id is not None:
            if actor.organization_id != lead.organization_id and not actor.is_superadmin():
                raise EmailServiceError("Access denied.", "forbidden")

        body_html = sanitize_html_body(body_html or "")
        body_text = (body_text or "").strip() or html_to_plaintext(body_html)
        if not body_html and body_text:
            body_html = plaintext_to_html(body_text)

        body_html, body_text = _append_privacy_footer(
            body_html, body_text, organization_id=lead.organization_id
        )

        if gdpr_legal_basis is None:
            from app.gdpr.settings import get_privacy_settings

            settings = get_privacy_settings(lead.organization_id)
            gdpr_legal_basis = lead.gdpr_legal_basis or settings.gdpr_default_legal_basis

        max_body = current_app.config.get("EMAIL_MAX_BODY_CHARS", 100_000)
        if len(body_html) > max_body or len(body_text) > max_body:
            raise EmailServiceError("Email body is too large.", "validation_error")

        org = db.session.get(Organization, lead.organization_id)
        from_name, from_email = _resolve_sender(org)
        if not from_email or not validate_email(from_email):
            raise EmailServiceError("Sender email is not configured.", "sender_not_configured")

        preview = body_preview(body_html or body_text)
        log = EmailLog(
            lead_id=lead.id,
            user_id=user_id,
            organization_id=lead.organization_id,
            subject=subject,
            body_html=body_html,
            body_text=body_text,
            status="failed",
            gdpr_legal_basis=gdpr_legal_basis,
        )
        db.session.add(log)
        db.session.flush()

        ok, message_id, error = _mailgun_send(
            to_email=lead.email,
            subject=subject,
            body_html=body_html,
            body_text=body_text,
            from_name=from_name,
            from_email=from_email,
            domain=_resolve_sending_domain(org),
            reply_to=organization_reply_to(org),
        )

        if ok:
            log.status = "sent"
            log.mailgun_message_id = message_id
            log.sent_at = datetime.now(timezone.utc)
            lead.last_contacted_at = log.sent_at
            activity = Activity(
                lead_id=lead.id,
                user_id=user_id,
                organization_id=lead.organization_id,
                type="email_sent",
                content=subject,
                metadata_json={
                    "message_id": message_id,
                    "body_preview": preview,
                    "email_log_id": log.id,
                },
            )
            db.session.add(activity)
            log_audit(
                "email_sent",
                user_id=user_id,
                organization_id=lead.organization_id,
                target_type="email_log",
                target_id=log.id,
                metadata={"lead_id": lead.id, "subject": subject[:120]},
            )
            return {"success": True, "email_log_id": log.id, "message_id": message_id}

        log.error_message = error
        log_audit(
            "email_failed",
            user_id=user_id,
            organization_id=lead.organization_id,
            target_type="email_log",
            target_id=log.id,
            metadata={"lead_id": lead.id, "error": (error or "")[:200]},
        )
        return {"success": False, "email_log_id": log.id, "error": error}

    @staticmethod
    def send_stream_health_alert(
        *, to_email: str, org_name: str, stale_streams: list[dict]
    ) -> dict:
        if not email_sending_enabled():
            return {"success": False, "error": "sending_disabled"}
        if not to_email or not validate_email(to_email):
            return {"success": False, "error": "invalid_email"}

        app_base_url = (current_app.config.get("APP_BASE_URL") or "").rstrip("/")
        settings_url = f"{app_base_url}/settings/streams" if app_base_url else "/settings/streams"
        rows_html = "".join(
            "<tr>"
            f"<td style='padding:8px;border:1px solid #E4E7EF;'>{html.escape(str(item.get('name') or ''))}</td>"
            f"<td style='padding:8px;border:1px solid #E4E7EF;'>{html.escape(str(item.get('last_lead_at') or '—'))}</td>"
            "</tr>"
            for item in stale_streams
        )
        subject = f"\u26a0 Liidivirta ei ole vastaanottanut liideja — {org_name}"
        body_html = (
            "<div style='font-family:Inter,Arial,sans-serif;color:#111827;'>"
            "<h2 style='color:#B45309;'>Varoitus: liidivirran aktiivisuus</h2>"
            "<p>Seuraavat liidivirrat eivat ole vastaanottaneet liideja 3+ paivaan:</p>"
            "<table style='border-collapse:collapse;width:100%;'>"
            "<thead><tr><th style='text-align:left;padding:8px;border:1px solid #E4E7EF;'>Liidivirta</th>"
            "<th style='text-align:left;padding:8px;border:1px solid #E4E7EF;'>Viimeksi aktiivinen</th></tr></thead>"
            f"<tbody>{rows_html}</tbody></table>"
            f"<p style='margin-top:16px;'><a href='{html.escape(settings_url)}'>Tarkista n8n-workflow</a></p>"
            "<p style='margin-top:20px;color:#6B7280;font-size:12px;'>FlowLeads</p>"
            "</div>"
        )
        body_text = "Seuraavat liidivirrat eivat ole vastaanottaneet liideja 3+ paivaan."
        from_name = current_app.config.get("MAILGUN_FROM_NAME", "FlowLeads")
        from_email = current_app.config.get("MAILGUN_FROM_EMAIL", "")
        ok, message_id, error = _mailgun_send(
            to_email=to_email,
            subject=subject,
            body_html=body_html,
            body_text=body_text,
            from_name=from_name,
            from_email=from_email,
        )
        return {"success": ok, "message_id": message_id, "error": error}

    @staticmethod
    @_account_email("password_reset")
    def send_password_reset_email(*, to_email: str, reset_url: str) -> dict:
        if not email_sending_enabled():
            return {"success": False, "error": "sending_disabled"}
        if not to_email or not validate_email(to_email):
            return {"success": False, "error": "invalid_email"}

        max_age_minutes = max(1, current_app.config.get("PASSWORD_RESET_MAX_AGE", 3600) // 60)
        subject = "FlowLeads – salasanan palautus"
        body_html = (
            "<div style='font-family:Inter,Arial,sans-serif;color:#111827;'>"
            "<h2>Salasanan palautus</h2>"
            "<p>Pyysit salasanan palautusta FlowLeads-tilillesi. Aseta uusi salasana alla olevasta linkistä:</p>"
            f"<p style='margin:20px 0;'><a href='{html.escape(reset_url)}' "
            "style='background:#2563EB;color:#fff;padding:10px 18px;border-radius:6px;text-decoration:none;'>"
            "Aseta uusi salasana</a></p>"
            f"<p style='color:#6B7280;font-size:13px;'>Linkki vanhenee {max_age_minutes} minuutin kuluttua. "
            "Jos et pyytänyt palautusta, voit jättää tämän viestin huomiotta.</p>"
            "<p style='margin-top:20px;color:#6B7280;font-size:12px;'>FlowLeads</p>"
            "</div>"
        )
        body_text = (
            f"Pyysit salasanan palautusta. Aseta uusi salasana: {reset_url} "
            f"(linkki vanhenee {max_age_minutes} minuutin kuluttua)"
        )
        from_name = current_app.config.get("MAILGUN_FROM_NAME", "FlowLeads")
        from_email = current_app.config.get("MAILGUN_FROM_EMAIL", "")
        ok, message_id, error = _mailgun_send(
            to_email=to_email,
            subject=subject,
            body_html=body_html,
            body_text=body_text,
            from_name=from_name,
            from_email=from_email,
            track_clicks=False,
        )
        return {"success": ok, "message_id": message_id, "error": error}

    @staticmethod
    @_account_email("teammate_invite")
    def send_teammate_invite_email(
        *, to_email: str, set_password_url: str, organization_name: str
    ) -> dict:
        if not email_sending_enabled():
            return {"success": False, "error": "sending_disabled"}
        if not to_email or not validate_email(to_email):
            return {"success": False, "error": "invalid_email"}

        subject = f"Sinut on lisätty FlowLeads-tiimiin ({organization_name})"
        body_html = (
            "<div style='font-family:Inter,Arial,sans-serif;color:#111827;'>"
            f"<h2>Tervetuloa tiimiin, {html.escape(organization_name)}</h2>"
            "<p>Sinut on lisätty organisaation FlowLeads-CRM-tilille. Aseta salasanasi "
            "alla olevasta linkistä päästäksesi sisään:</p>"
            f"<p style='margin:20px 0;'><a href='{html.escape(set_password_url)}' "
            "style='background:#2563EB;color:#fff;padding:10px 18px;border-radius:6px;text-decoration:none;'>"
            "Aseta salasana</a></p>"
            "<p style='color:#6B7280;font-size:13px;'>Linkki on kertakäyttöinen ja voimassa 7 päivää.</p>"
            "<p style='margin-top:20px;color:#6B7280;font-size:12px;'>FlowLeads</p>"
            "</div>"
        )
        body_text = (
            "Sinut on lisätty organisaation FlowLeads-tilille. Aseta salasanasi: "
            f"{set_password_url}"
        )
        from_name = current_app.config.get("MAILGUN_FROM_NAME", "FlowLeads")
        from_email = current_app.config.get("MAILGUN_FROM_EMAIL", "")
        ok, message_id, error = _mailgun_send(
            to_email=to_email,
            subject=subject,
            body_html=body_html,
            body_text=body_text,
            from_name=from_name,
            from_email=from_email,
            track_clicks=False,
        )
        return {"success": ok, "message_id": message_id, "error": error}

    @staticmethod
    @_account_email("onboarding_complete")
    def send_onboarding_complete_email(
        *, to_email: str, organization_name: str, login_url: str
    ) -> dict:
        if not email_sending_enabled():
            return {"success": False, "error": "sending_disabled"}
        if not to_email or not validate_email(to_email):
            return {"success": False, "error": "invalid_email"}

        subject = "FlowLeads-tilisi on käyttövalmis"
        body_html = (
            "<div style='font-family:Inter,Arial,sans-serif;color:#111827;'>"
            f"<h2>Tervetuloa, {html.escape(organization_name)}</h2>"
            "<p>Käyttöönotto on valmis. Voit kirjautua sisään sähköpostiosoitteellasi ja "
            "valitsemallasi salasanalla:</p>"
            f"<p style='margin:20px 0;'><a href='{html.escape(login_url)}' "
            "style='background:#2563EB;color:#fff;padding:10px 18px;border-radius:6px;text-decoration:none;'>"
            "Kirjaudu sisään</a></p>"
            "<p style='margin-top:20px;color:#6B7280;font-size:12px;'>FlowLeads</p>"
            "</div>"
        )
        body_text = f"Tilisi on käyttövalmis. Kirjaudu sisään: {login_url}"
        from_name = current_app.config.get("MAILGUN_FROM_NAME", "FlowLeads")
        from_email = current_app.config.get("MAILGUN_FROM_EMAIL", "")
        ok, message_id, error = _mailgun_send(
            to_email=to_email,
            subject=subject,
            body_html=body_html,
            body_text=body_text,
            from_name=from_name,
            from_email=from_email,
            track_clicks=False,
        )
        return {"success": ok, "message_id": message_id, "error": error}

    @staticmethod
    @_account_email("customer_invite")
    def send_customer_invite_email(
        *, to_email: str, invite_url: str, organization_name: str, ttl_days: int
    ) -> dict:
        if not email_sending_enabled():
            return {"success": False, "error": "sending_disabled"}
        if not to_email or not validate_email(to_email):
            return {"success": False, "error": "invalid_email"}

        subject = f"Tervetuloa FlowLeadsiin, {organization_name}"
        body_html = (
            "<div style='font-family:Inter,Arial,sans-serif;color:#111827;'>"
            f"<h2>Tervetuloa, {html.escape(organization_name)}</h2>"
            "<p>Sinut on kutsuttu FlowLeads-CRM:ään. Viimeistele käyttöönotto alla olevasta "
            "linkistä asettamalla salasana.</p>"
            f"<p style='margin:20px 0;'><a href='{html.escape(invite_url)}' "
            "style='background:#2563EB;color:#fff;padding:10px 18px;border-radius:6px;text-decoration:none;'>"
            "Aloita käyttöönotto</a></p>"
            f"<p style='color:#6B7280;font-size:13px;'>Linkki on kertakäyttöinen ja vanhenee "
            f"{ttl_days} vuorokauden kuluttua.</p>"
            "<p style='margin-top:20px;color:#6B7280;font-size:12px;'>FlowLeads</p>"
            "</div>"
        )
        body_text = (
            f"Tervetuloa, {organization_name}. Viimeistele käyttöönotto: {invite_url} "
            f"(kertakäyttöinen, vanhenee {ttl_days} vuorokauden kuluttua)"
        )
        from_name = current_app.config.get("MAILGUN_FROM_NAME", "FlowLeads")
        from_email = current_app.config.get("MAILGUN_FROM_EMAIL", "")
        ok, message_id, error = _mailgun_send(
            to_email=to_email,
            subject=subject,
            body_html=body_html,
            body_text=body_text,
            from_name=from_name,
            from_email=from_email,
            track_clicks=False,
        )
        return {"success": ok, "message_id": message_id, "error": error}

    @staticmethod
    def send_lead_stale_alert(
        *, to_email: str, org_name: str, last_lead_at: datetime, days: int
    ) -> dict:
        if not email_sending_enabled():
            return {"success": False, "error": "sending_disabled"}
        if not to_email or not validate_email(to_email):
            return {"success": False, "error": "invalid_email"}

        app_base_url = (current_app.config.get("APP_BASE_URL") or "").rstrip("/")
        settings_url = f"{app_base_url}/settings/leads" if app_base_url else "/settings/leads"
        last_seen = (
            last_lead_at.isoformat().replace("+00:00", "Z")
            if isinstance(last_lead_at, datetime)
            else str(last_lead_at or "")
        )
        subject = f"Ei uusia liideja {days} paivaan — {org_name}"
        body_html = (
            "<div style='font-family:Inter,Arial,sans-serif;color:#111827;'>"
            "<h2 style='color:#B45309;'>Ei uusia liideja</h2>"
            f"<p>Viimeisin liidi saapui {html.escape(last_seen)} — onko kaikki kunnossa?</p>"
            f"<p><a href='{html.escape(settings_url)}' "
            "style='display:inline-block;background:#2563EB;color:#fff;padding:10px 16px;"
            "text-decoration:none;border-radius:8px;'>Tarkista liidiasetukset</a></p>"
            "<p style='margin-top:20px;color:#6B7280;font-size:12px;'>FlowLeads</p>"
            "</div>"
        )
        body_text = (
            f"Viimeisin liidi saapui {last_seen} — onko kaikki kunnossa?\n"
            f"Tarkista liidiasetukset: {settings_url}"
        )
        from_name = current_app.config.get("MAILGUN_FROM_NAME", "FlowLeads")
        from_email = current_app.config.get("MAILGUN_FROM_EMAIL", "")
        ok, message_id, error = _mailgun_send(
            to_email=to_email,
            subject=subject,
            body_html=body_html,
            body_text=body_text,
            from_name=from_name,
            from_email=from_email,
        )
        return {"success": ok, "message_id": message_id, "error": error}

    @staticmethod
    def send_new_leads_digest(*, to_email: str, org_name: str, leads: list[dict]) -> dict:
        if not email_sending_enabled():
            return {"success": False, "error": "sending_disabled"}
        if not to_email or not validate_email(to_email):
            return {"success": False, "error": "invalid_email"}

        app_base_url = (current_app.config.get("APP_BASE_URL") or "").rstrip("/")
        leads_url = f"{app_base_url}/leads" if app_base_url else "/leads"
        rows_html = "".join(
            "<tr>"
            f"<td style='padding:8px;border:1px solid #E4E7EF;'>{html.escape(str(item.get('label') or ''))}</td>"
            f"<td style='padding:8px;border:1px solid #E4E7EF;'>{html.escape(str(item.get('source') or ''))}</td>"
            f"<td style='padding:8px;border:1px solid #E4E7EF;'>{html.escape(str(item.get('region') or ''))}</td>"
            "</tr>"
            for item in leads
        )
        subject = f"{len(leads)} uutta liidiä — {org_name}"
        body_html = (
            "<div style='font-family:Inter,Arial,sans-serif;color:#111827;'>"
            f"<h2>{len(leads)} uutta liidiä</h2>"
            "<table style='border-collapse:collapse;width:100%;'>"
            "<thead><tr>"
            "<th style='text-align:left;padding:8px;border:1px solid #E4E7EF;'>Liidi</th>"
            "<th style='text-align:left;padding:8px;border:1px solid #E4E7EF;'>Lähde</th>"
            "<th style='text-align:left;padding:8px;border:1px solid #E4E7EF;'>Alue</th>"
            "</tr></thead>"
            f"<tbody>{rows_html}</tbody></table>"
            f"<p style='margin-top:16px;'><a href='{html.escape(leads_url)}'>Avaa liidit CRM:ssä</a></p>"
            "<p style='margin-top:20px;color:#6B7280;font-size:12px;'>FlowLeads — voit poistaa tämän koosteen "
            "käytöstä liidiasetuksista.</p>"
            "</div>"
        )
        body_text = f"{len(leads)} uutta liidiä. Avaa CRM:ssä: {leads_url}"
        from_name = current_app.config.get("MAILGUN_FROM_NAME", "FlowLeads")
        from_email = current_app.config.get("MAILGUN_FROM_EMAIL", "")
        ok, message_id, error = _mailgun_send(
            to_email=to_email,
            subject=subject,
            body_html=body_html,
            body_text=body_text,
            from_name=from_name,
            from_email=from_email,
        )
        return {"success": ok, "message_id": message_id, "error": error}

    @staticmethod
    def send_search_job_failed_alert(*, to_email: str, failed_jobs: list[dict]) -> dict:
        """Operational alert to a superadmin: one or more search jobs ended up
        failed (incl. jobs the stuck-job reaper gave up on after max retries)."""
        if not email_sending_enabled():
            return {"success": False, "error": "sending_disabled"}
        if not to_email or not validate_email(to_email):
            return {"success": False, "error": "invalid_email"}

        rows_html = "".join(
            "<tr>"
            f"<td style='padding:8px;border:1px solid #E4E7EF;'>{html.escape(str(item.get('organization_name') or ''))}</td>"
            f"<td style='padding:8px;border:1px solid #E4E7EF;'>{html.escape(str(item.get('profile_name') or ''))}</td>"
            f"<td style='padding:8px;border:1px solid #E4E7EF;'>{item.get('job_id')}</td>"
            f"<td style='padding:8px;border:1px solid #E4E7EF;'>{html.escape(str(item.get('error_message') or '')[:200])}</td>"
            "</tr>"
            for item in failed_jobs
        )
        subject = f"⚠ {len(failed_jobs)} hakutyö epäonnistui"
        body_html = (
            "<div style='font-family:Inter,Arial,sans-serif;color:#111827;'>"
            "<h2 style='color:#B45309;'>Hakutyöt epäonnistuivat</h2>"
            "<table style='border-collapse:collapse;width:100%;'>"
            "<thead><tr>"
            "<th style='text-align:left;padding:8px;border:1px solid #E4E7EF;'>Organisaatio</th>"
            "<th style='text-align:left;padding:8px;border:1px solid #E4E7EF;'>Hakuprofiili</th>"
            "<th style='text-align:left;padding:8px;border:1px solid #E4E7EF;'>Job</th>"
            "<th style='text-align:left;padding:8px;border:1px solid #E4E7EF;'>Virhe</th>"
            "</tr></thead>"
            f"<tbody>{rows_html}</tbody></table>"
            "<p style='margin-top:20px;color:#6B7280;font-size:12px;'>FlowLeads</p>"
            "</div>"
        )
        body_text = f"{len(failed_jobs)} hakutyö(t) epäonnistuivat. Tarkista admin-paneelista."
        from_name = current_app.config.get("MAILGUN_FROM_NAME", "FlowLeads")
        from_email = current_app.config.get("MAILGUN_FROM_EMAIL", "")
        ok, message_id, error = _mailgun_send(
            to_email=to_email,
            subject=subject,
            body_html=body_html,
            body_text=body_text,
            from_name=from_name,
            from_email=from_email,
        )
        return {"success": ok, "message_id": message_id, "error": error}

    @staticmethod
    def send_catalogue_alert(*, to_email: str, problems: list[str]) -> dict:
        """Operational alert to a superadmin: the Oikotie listing catalogue
        (n8n Crawler / Analyzer) looks broken, so customers stop getting leads."""
        if not email_sending_enabled():
            return {"success": False, "error": "sending_disabled"}
        if not to_email or not validate_email(to_email):
            return {"success": False, "error": "invalid_email"}

        items_html = "".join(f"<li>{html.escape(str(problem))}</li>" for problem in problems)
        subject = "⚠ FlowLeads: kohdekatalogin keruussa on ongelma"
        body_html = (
            "<div style='font-family:Inter,Arial,sans-serif;color:#111827;'>"
            "<h2 style='color:#B45309;'>Kohdekatalogi tarvitsee huomiota</h2>"
            f"<ul>{items_html}</ul>"
            "<p>Asiakkaat eivät saa uusia liidejä ennen kuin tämä on korjattu. "
            "Tarkista n8n:n Crawler- ja Analyzer-workflowt sekä hallinnan sivu Kohdekatalogi.</p>"
            "<p style='margin-top:20px;color:#6B7280;font-size:12px;'>FlowLeads</p>"
            "</div>"
        )
        body_text = "Kohdekatalogi tarvitsee huomiota:\n- " + "\n- ".join(str(p) for p in problems)
        from_name = current_app.config.get("MAILGUN_FROM_NAME", "FlowLeads")
        from_email = current_app.config.get("MAILGUN_FROM_EMAIL", "")
        ok, message_id, error = _mailgun_send(
            to_email=to_email,
            subject=subject,
            body_html=body_html,
            body_text=body_text,
            from_name=from_name,
            from_email=from_email,
        )
        return {"success": ok, "message_id": message_id, "error": error}


def send_system_message(message) -> bool:
    """Send a Flask-Mail `Message` built by a system notification (proposal
    accepted, GDPR export ready, backup alert, ...) through the Mailgun HTTP
    API, like every other email of the app.

    These used to go out with Flask-Mail over SMTP, using the Mailgun API key
    as the SMTP password. Mailgun does not accept that, so they never arrived.
    Returns True when every recipient was accepted."""
    if not email_sending_enabled():
        return False
    from_name = current_app.config.get("MAILGUN_FROM_NAME", "FlowLeads")
    from_email = current_app.config.get("MAILGUN_FROM_EMAIL", "")
    body_text = message.body or ""
    body_html = message.html or plaintext_to_html(body_text)
    all_ok = True
    for recipient in message.recipients or []:
        ok, _message_id, error = _mailgun_send(
            to_email=recipient,
            subject=message.subject or "",
            body_html=body_html,
            body_text=body_text,
            from_name=from_name,
            from_email=from_email,
            reply_to=getattr(message, "reply_to", None) or None,
        )
        if not ok:
            all_ok = False
            current_app.logger.warning("System email to %s failed: %s", recipient, error)
    return all_ok


class TemplateService:
    @staticmethod
    def list_for_organization(organization_id: int) -> list[EmailTemplate]:
        seed_system_email_templates()
        return (
            EmailTemplate.query.filter(
                (EmailTemplate.organization_id == organization_id)
                | (EmailTemplate.organization_id.is_(None))
            )
            .order_by(EmailTemplate.organization_id.asc().nullsfirst(), EmailTemplate.name.asc())
            .all()
        )

    @staticmethod
    def list_sales_templates(organization_id: int) -> list[EmailTemplate]:
        """Templates a salesperson can pick for an email to a lead."""
        from app.email.seed import INTERNAL_TEMPLATE_NAMES

        return [
            template
            for template in TemplateService.list_for_organization(organization_id)
            if not (template.organization_id is None and template.name in INTERNAL_TEMPLATE_NAMES)
        ]

    @staticmethod
    def get_template(template_id: int, organization_id: int | None) -> EmailTemplate:
        template = db.session.get(EmailTemplate, template_id)
        if not template:
            raise EmailServiceError("Template not found.", "not_found")
        if template.organization_id is not None and template.organization_id != organization_id:
            raise EmailServiceError("Template not found.", "not_found")
        return template

    @staticmethod
    def render_for_lead(template: EmailTemplate, lead: Lead, sender_name: str) -> dict[str, str]:
        context = build_template_context(lead, sender_name)
        return {
            "subject": render_template_text(template.subject_template, context),
            "body_html": render_template_text(template.body_html_template, context),
            "body_text": render_template_text(template.body_text_template or "", context),
        }

    @staticmethod
    def create_template(
        organization_id: int,
        user_id: int,
        *,
        name: str,
        subject_template: str,
        body_html_template: str,
        body_text_template: str | None = None,
        variables: list | None = None,
    ) -> EmailTemplate:
        ok, err = validate_template_variables(
            subject_template, body_html_template, body_text_template or ""
        )
        if not ok:
            raise EmailServiceError(err, "validation_error")
        clean_name = name.strip()[:120]
        if EmailTemplate.query.filter_by(organization_id=organization_id, name=clean_name).first():
            # the unique constraint would otherwise surface as a 500
            raise EmailServiceError("Samanniminen sähköpostimalli on jo olemassa.", "duplicate_name")
        template = EmailTemplate(
            organization_id=organization_id,
            name=clean_name,
            subject_template=subject_template.strip()[:255],
            body_html_template=body_html_template,
            body_text_template=body_text_template,
            variables=variables,
            created_by=user_id,
        )
        db.session.add(template)
        db.session.flush()
        log_audit(
            "email_template_created",
            user_id=user_id,
            organization_id=organization_id,
            target_type="email_template",
            target_id=template.id,
            metadata={"name": template.name},
        )
        return template

    @staticmethod
    def update_template(template: EmailTemplate, user_id: int, **fields) -> EmailTemplate:
        ok, err = validate_template_variables(
            fields.get("subject_template", template.subject_template),
            fields.get("body_html_template", template.body_html_template),
            fields.get("body_text_template", template.body_text_template or ""),
        )
        if not ok:
            raise EmailServiceError(err, "validation_error")
        for key, value in fields.items():
            if hasattr(template, key) and value is not None:
                setattr(template, key, value)
        log_audit(
            "email_template_updated",
            user_id=user_id,
            organization_id=template.organization_id,
            target_type="email_template",
            target_id=template.id,
            metadata={"name": template.name},
        )
        return template

    @staticmethod
    def delete_template(template: EmailTemplate, user_id: int) -> None:
        if template.is_system:
            raise EmailServiceError("System templates cannot be deleted.", "forbidden")
        log_audit(
            "email_template_deleted",
            user_id=user_id,
            organization_id=template.organization_id,
            target_type="email_template",
            target_id=template.id,
            metadata={"name": template.name},
        )
        db.session.delete(template)


def get_email_log_for_org(email_log_id: int, organization_id: int) -> EmailLog:
    log = EmailLog.query.filter_by(id=email_log_id, organization_id=organization_id).first()
    if not log:
        raise EmailServiceError("Email not found.", "not_found")
    return log


def list_email_logs_for_lead(lead_id: int, organization_id: int) -> list[EmailLog]:
    get_lead_for_org(lead_id, organization_id)
    return (
        EmailLog.query.filter_by(lead_id=lead_id, organization_id=organization_id)
        .order_by(EmailLog.created_at.desc())
        .all()
    )


def update_organization_email_settings(
    organization: Organization,
    *,
    email_from_name: str | None,
    email_from_email: str | None,
    mailgun_domain: str | None,
    user_id: int,
) -> Organization:
    if email_from_email and not validate_email(email_from_email):
        raise EmailServiceError("Invalid from email address.", "validation_error")
    organization.email_from_name = (email_from_name or "").strip()[:120] or None
    organization.email_from_email = (email_from_email or "").strip()[:255] or None
    new_domain = (mailgun_domain or "").strip()[:255] or None
    if new_domain != organization.mailgun_domain:
        organization.mailgun_domain_verified_at = None
    organization.mailgun_domain = new_domain
    log_audit(
        "email_settings_updated",
        user_id=user_id,
        organization_id=organization.id,
        target_type="organization",
        target_id=organization.id,
    )
    return organization


def register_organization_domain(organization: Organization) -> list[dict]:
    """Register organization.mailgun_domain with Mailgun. Returns the DNS
    records (SPF/DKIM) the customer needs to add at their DNS provider."""
    from app.email.mailgun_domains import MailgunDomainError, add_domain, extract_sending_dns_records

    domain = (organization.mailgun_domain or "").strip()
    if not domain:
        raise EmailServiceError("Set a sending domain first.", "no_domain")

    try:
        record = add_domain(domain)
    except MailgunDomainError as exc:
        raise EmailServiceError(exc.message, exc.code) from exc

    log_audit(
        "mailgun_domain_registered",
        organization_id=organization.id,
        target_type="organization",
        target_id=organization.id,
        metadata={"domain": domain},
    )
    return extract_sending_dns_records(record)


def check_organization_domain_status(organization: Organization) -> list[dict]:
    """Refresh verification status from Mailgun. Sets/clears
    mailgun_domain_verified_at based on whether every DNS record is valid."""
    from app.email.mailgun_domains import (
        MailgunDomainError,
        extract_sending_dns_records,
        get_domain_status,
        is_domain_fully_verified,
        trigger_verification,
    )

    domain = (organization.mailgun_domain or "").strip()
    if not domain:
        raise EmailServiceError("No sending domain configured.", "no_domain")

    try:
        trigger_verification(domain)
        record = get_domain_status(domain)
    except MailgunDomainError as exc:
        raise EmailServiceError(exc.message, exc.code) from exc

    verified = is_domain_fully_verified(record)
    was_verified = organization.mailgun_domain_verified_at is not None
    organization.mailgun_domain_verified_at = datetime.now(timezone.utc) if verified else None

    if verified and not was_verified:
        log_audit(
            "mailgun_domain_verified",
            organization_id=organization.id,
            target_type="organization",
            target_id=organization.id,
            metadata={"domain": domain},
        )

    return extract_sending_dns_records(record)


def verify_mailgun_webhook_signature(timestamp: str, token: str, signature: str) -> bool:
    signing_key = current_app.config.get("MAILGUN_WEBHOOK_SIGNING_KEY")
    if not signing_key:
        return False
    payload = f"{timestamp}{token}".encode("utf-8")
    digest = hmac.new(signing_key.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(digest, signature)


def handle_mailgun_webhook(event_data: dict) -> bool:
    event = (event_data.get("event") or "").lower()
    message_headers = event_data.get("message", {}) or {}
    if isinstance(message_headers, dict):
        headers = message_headers.get("headers") or {}
        message_id = headers.get("message-id") if isinstance(headers, dict) else None
    else:
        message_id = None
    if not message_id:
        message_id = event_data.get("message-id")
    if not message_id:
        return False

    # Events carry the bare id; the send API returned (and we stored) "<id>".
    variants = _message_id_variants(str(message_id))
    if not variants:
        return False
    log = EmailLog.query.filter(EmailLog.mailgun_message_id.in_(variants)).first()
    if not log:
        return False

    status_map = {
        "delivered": "delivered",
        "bounced": "bounced",
        "failed": "failed",
        "opened": "opened",
        "clicked": "clicked",
    }
    new_status = status_map.get(event)
    # Mailgun's events can arrive out of order: a late "delivered" must not
    # turn an opened message back into merely delivered
    progress = {"queued": 0, "sent": 1, "delivered": 2, "opened": 3, "clicked": 4}
    if new_status and new_status in EMAIL_LOG_STATUSES:
        if new_status not in progress or progress.get(new_status, 0) >= progress.get(log.status, 0):
            log.status = new_status
        log.updated_at = datetime.now(timezone.utc)

    if event in ("opened", "clicked"):
        # sequence step statistics (EmailSequenceSent); a click means it was opened too
        from app.sequences.models import EmailSequenceSent

        now = datetime.now(timezone.utc)
        for sent in EmailSequenceSent.query.filter_by(email_log_id=log.id).all():
            if sent.opened_at is None:
                sent.opened_at = now
            if event == "clicked" and sent.clicked_at is None:
                sent.clicked_at = now

    if event == "opened":
        activity = Activity(
            lead_id=log.lead_id,
            user_id=log.user_id,
            organization_id=log.organization_id,
            type="email_opened",
            content=log.subject,
            metadata_json={"email_log_id": log.id, "event": "opened", "message_id": message_id},
        )
        db.session.add(activity)
        from app.automations.triggers import fire_automation_trigger

        fire_automation_trigger(
            "email_opened",
            {
                "lead_id": log.lead_id,
                "email_log_id": log.id,
                "template_id": None,
            },
            log.organization_id,
        )
    elif event == "clicked":
        activity = Activity(
            lead_id=log.lead_id,
            user_id=log.user_id,
            organization_id=log.organization_id,
            type="email_clicked",
            content=log.subject,
            metadata_json={"email_log_id": log.id, "event": "clicked", "message_id": message_id},
        )
        db.session.add(activity)

    log_audit(
        "email_webhook_received",
        organization_id=log.organization_id,
        target_type="email_log",
        target_id=log.id,
        metadata={"event": event, "message_id": message_id},
    )
    return True


def _message_id_variants(value: str | None) -> list[str]:
    """Both forms ("<id>" and bare "id") since EmailLog.mailgun_message_id
    is stored exactly as Mailgun's send API returned it (usually bracketed),
    while header values we need to match against are not guaranteed to be."""
    if not value:
        return []
    trimmed = value.strip()
    if not trimmed:
        return []
    bare = trimmed.strip("<>").strip()
    if not bare:
        return []
    return [bare, f"<{bare}>"]


def handle_inbound_reply(form_data: dict) -> bool:
    """Match an inbound Mailgun reply back to the lead it answers.

    Deliberately matches only via the In-Reply-To/References header against
    EmailLog.mailgun_message_id — the message we actually sent — rather than
    by sender address, which could resolve to the wrong lead/organization if
    the same person's address appears in more than one tenant's data.
    """
    references = form_data.get("References") or ""
    candidate_ids: list[str] = []
    for raw_id in [form_data.get("In-Reply-To"), *references.split()]:
        candidate_ids.extend(_message_id_variants(raw_id))
    if not candidate_ids:
        return False

    log = EmailLog.query.filter(EmailLog.mailgun_message_id.in_(candidate_ids)).first()
    if not log:
        return False

    from app.sequences.services import SequenceService

    SequenceService.handle_reply(log.lead_id)

    body_preview_text = body_preview(form_data.get("stripped-text") or form_data.get("body-plain") or "")
    LeadService.log_activity(
        log.lead_id,
        None,
        "email_reply_received",
        content=body_preview_text,
        metadata={"email_log_id": log.id, "sender": form_data.get("sender")},
    )

    log_audit(
        "email_reply_received",
        organization_id=log.organization_id,
        target_type="email_log",
        target_id=log.id,
        metadata={"lead_id": log.lead_id},
    )
    return True


def send_test_email_to_user(user: User) -> dict:
    if not user.email:
        raise EmailServiceError("User has no email.", "validation_error")
    return send_test_email_to_address(user.email, user_id=user.id)


def send_test_email_to_address(email: str, *, user_id: int | None = None) -> dict:
    if not email_sending_enabled():
        raise EmailServiceError("Email sending is disabled.", "sending_disabled")

    from_name = current_app.config.get("MAILGUN_FROM_NAME", "FlowLeads")
    from_email = current_app.config.get("MAILGUN_FROM_EMAIL")
    ok, message_id, error = _mailgun_send(
        to_email=email,
        subject="FlowLeads-testiviesti",
        body_html="<p>Tämä on FlowLeadsin testiviesti. Sähköpostin lähetys toimii.</p>",
        body_text="Tämä on FlowLeadsin testiviesti. Sähköpostin lähetys toimii.",
        from_name=from_name,
        from_email=from_email or "",
    )
    if ok:
        log_audit(
            "email_test_sent",
            user_id=user_id,
            metadata={"message_id": message_id, "to": email},
        )
        return {"success": True, "message_id": message_id}
    log_audit(
        "email_test_failed",
        user_id=user_id,
        metadata={"to": email, "error": (error or "")[:200]},
    )
    return {"success": False, "error": error}


def paginate_email_logs(page: int = 1, per_page: int = 25, organization_id: int | None = None):
    query = EmailLog.query.order_by(EmailLog.created_at.desc())
    if organization_id:
        query = query.filter_by(organization_id=organization_id)
    return query.paginate(page=page, per_page=per_page, error_out=False)
