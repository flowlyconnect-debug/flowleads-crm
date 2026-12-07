"""Lead detail plan card: AI summary, next-step recommendation and score.

No e-mail templates or call scripts: customers write their own sales texts."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.extensions import db
from app.leads.models import Activity, Lead
from app.leads.services import LeadService
from app.users.models import User

RISK_RECOMMENDATIONS = frozenset(
    {"Ota yhteyttä nyt", "Muistuta tarjouksesta", "Seuraa välittömästi"}
)
FOLLOWUP_RECOMMENDATIONS = frozenset({"Muistuta tarjouksesta", "Seuraa välittömästi"})

def _days_since_contact(lead: Lead, organization_id: int, now: datetime) -> int | None:
    row = (
        Activity.query.filter_by(lead_id=lead.id, organization_id=organization_id)
        .order_by(Activity.created_at.desc())
        .first()
    )
    last = row.created_at if row else lead.last_contacted_at
    if last is None:
        return None
    if last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    return max(0, (now - last).days)


def _format_recommendation(lead: Lead, text: str, organization_id: int, now: datetime) -> str:
    if text == "Ota yhteyttä nyt":
        contact_days = _days_since_contact(lead, organization_id, now)
        if contact_days is not None and contact_days > 0:
            return f"Ota yhteyttä — {contact_days} pv hiljaa"
    return text


def score_label(score: int | None) -> str:
    if score is None:
        return "Ei pisteytystä — rikasta liidi AI:lla"
    if score >= 80:
        return "Korkea osuvuus — toimi nopeasti"
    if score >= 60:
        return "Hyvä liidi — seuraa aktiivisesti"
    if score >= 40:
        return "Kohtalainen — tarvitsee lisää tietoa"
    return "Heikko osuvuus — matala prioriteetti"


def score_bar_class(score: int | None) -> str:
    if score is None:
        return "playbook-score--none"
    if score >= 70:
        return "playbook-score--high"
    if score >= 40:
        return "playbook-score--mid"
    return "playbook-score--low"


def recommendation_type(text: str | None) -> str:
    if not text:
        return "opportunity"
    if text == "Lähetä tarjous":
        return "opportunity"
    if text in FOLLOWUP_RECOMMENDATIONS:
        return "followup"
    if text in RISK_RECOMMENDATIONS or "hiljaa" in text.lower():
        return "risk"
    return "opportunity"


def recommendation_pill_class(rec_type: str) -> str:
    return {
        "risk": "playbook-pill--risk",
        "followup": "playbook-pill--followup",
        "opportunity": "playbook-pill--opportunity",
    }.get(rec_type, "playbook-pill--opportunity")


def _attach_ai_recommendation(lead: Lead, organization_id: int, now: datetime) -> str | None:
    from app.proposals.models import Proposal

    seven_days_ago = now - timedelta(days=7)
    has_any_proposal = (
        db.session.query(Proposal.id)
        .filter(
            Proposal.organization_id == organization_id,
            Proposal.lead_id == lead.id,
        )
        .first()
        is not None
    )
    has_old_unviewed = (
        db.session.query(Proposal.id)
        .filter(
            Proposal.organization_id == organization_id,
            Proposal.lead_id == lead.id,
            Proposal.status == "sent",
            Proposal.sent_at.isnot(None),
            Proposal.sent_at <= seven_days_ago,
        )
        .first()
        is not None
    )
    has_heavily_viewed = (
        db.session.query(Proposal.id)
        .filter(
            Proposal.organization_id == organization_id,
            Proposal.lead_id == lead.id,
            Proposal.opened_count >= 3,
        )
        .first()
        is not None
    )
    raw = LeadService._pipeline_ai_recommendation(
        lead,
        now=now,
        has_any_proposal=has_any_proposal,
        has_old_unviewed_proposal=has_old_unviewed,
        has_heavily_viewed_proposal=has_heavily_viewed,
    )
    if not raw:
        return None
    return _format_recommendation(lead, raw, organization_id, now)


def get_playbook_data(lead: Lead, organization_id: int, user: User | None = None) -> dict:
    now = datetime.now(timezone.utc)
    recommendation = _attach_ai_recommendation(lead, organization_id, now)
    rec_type = recommendation_type(recommendation)
    score = lead.score
    return {
        "ai_summary": lead.ai_summary or "",
        "ai_enrichment_status": lead.ai_enrichment_status,
        "ai_recommendation": recommendation or "",
        "recommendation_type": rec_type,
        "recommendation_pill_class": recommendation_pill_class(rec_type),
        "score": score,
        "score_label": score_label(score),
        "score_bar_class": score_bar_class(score),
    }
