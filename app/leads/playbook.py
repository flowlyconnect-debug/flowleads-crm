"""AI Playbook — rule-based sales guidance for lead detail."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from app.email.utils import sender_display_name
from app.extensions import db
from app.leads.models import Activity, Lead
from app.leads.services import LeadService
from app.streams.models import OrgLeadSettings
from app.users.models import User

RISK_RECOMMENDATIONS = frozenset(
    {"Ota yhteyttä nyt", "Muistuta tarjouksesta", "Seuraa välittömästi"}
)
FOLLOWUP_RECOMMENDATIONS = frozenset({"Muistuta tarjouksesta", "Seuraa välittömästi"})

INDUSTRY_QUESTIONS = {
    "SaaS": "ohjelmistopalveluiden skaalautuminen ja asiakashankinta",
    "Rakentaminen": "projektinhallinta ja tarjousprosessien tehostaminen",
    "Teollisuus": "tuotannon digitalisaatio",
    "Kauppa": "verkkomyynnin ja asiakaskokemuksen kehittäminen",
    "Terveys": "potilas- ja potilastietojärjestelmien integraatiot",
    "Rahoitus": "sääntelyn noudattaminen ja prosessiautomaatio",
}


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


def _resolve_industry(lead: Lead, organization_id: int) -> str:
    if lead.industry:
        return lead.industry
    if lead.ai_company_info and lead.ai_company_info.get("industry"):
        return str(lead.ai_company_info["industry"]).strip()
    settings = OrgLeadSettings.query.filter_by(organization_id=organization_id).first()
    if settings and settings.default_industry:
        return settings.default_industry
    return ""


def _industry_question(industry: str) -> str:
    for key, question in INDUSTRY_QUESTIONS.items():
        if industry and key.lower() in industry.lower():
            return question
    return "jokin korjaus- tai kehityshanke"


def _shorten_summary(summary: str | None, max_len: int = 120) -> str:
    if not summary:
        return ""
    text = summary.strip()
    match = re.match(r"^(.+?[.!?])(?:\s|$)", text)
    sentence = match.group(1) if match else text
    if len(sentence) > max_len:
        return sentence[: max_len - 1].rstrip() + "…"
    return sentence


# Renovation type -> how it reads after "taloyhtiössä on suunnitteilla ...".
_RENOVATION_PHRASES = {
    "Lukkoremontti / kulunvalvonta": "lukkoremontti tai kulunvalvonnan uusiminen",
    "Vesikalusteiden uusiminen / korjaaminen": "vesikalusteiden uusiminen tai korjaaminen",
    "Lämpöjohtoverkoston vianetsintä / tasapainotus": "lämpöjohtoverkoston vianetsintä tai tasapainotus",
    "Sähkö- ja tietoliikennejärjestelmät": "sähkö- ja tietoliikennejärjestelmien uusiminen",
    "Huoneistoremontit": "huoneistoremontteja",
    "Muu remontti": "korjaushanke",
}


def _renovation_context(lead: Lead) -> dict[str, str]:
    """Catalogue facts of the lead (empty strings when unknown)."""
    rtype = lead._meta("remonttityyppi")
    phrase = _RENOVATION_PHRASES.get(rtype, rtype.lower()) if rtype else "korjaushanke"
    timing = lead._meta("remontin_ajankohta")
    place = ", ".join(p for p in (lead._meta("osoite"), lead._meta("kaupunki")) if p)
    return {
        "housing": lead.housing_company,
        "type": rtype,
        "phrase": phrase,
        "timing": timing,
        "place": place,
    }


def _greeting(lead: Lead) -> str:
    first_name = (lead.first_name or "").strip()
    return f"Hei {first_name}," if first_name else "Hei,"


def _introduction(sender_name: str, sender_company: str) -> str:
    if sender_company and sender_company != sender_name:
        return f"Olen {sender_name} yrityksestä {sender_company}."
    return f"Olen {sender_name}."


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


def build_email_template(
    lead: Lead,
    *,
    sender_name: str,
    industry: str,
    recommendation: str | None,
    sender_company: str = "",
) -> dict[str, str]:
    """First email to the lead. For a catalogue lead it is about the housing
    company's upcoming renovation; it never names Flowly or FlowLeads, because
    the customer's salesperson sends it in their own company's name."""
    intro = _introduction(sender_name, sender_company)
    signature = "\n".join(p for p in (sender_name, sender_company if sender_company != sender_name else "") if p)
    ctx = _renovation_context(lead)
    if ctx["housing"]:
        timing = f" (arvioitu ajankohta {ctx['timing']})" if ctx["timing"] else ""
        place = f", {ctx['place']}" if ctx["place"] else ""
        subject = f"{ctx['type'] or 'Korjaushanke'} – {ctx['housing']}"
        body = (
            f"{_greeting(lead)}\n\n"
            f"{intro} Saimme tiedon, että taloyhtiössä {ctx['housing']}{place} on suunnitteilla "
            f"{ctx['phrase']}{timing}.\n\n"
            "Toteutamme taloyhtiöiden korjaushankkeita ja autamme mielellämme jo suunnitteluvaiheessa: "
            "kustannusarvio, aikataulu ja toteutustapa asukkaiden kannalta.\n\n"
            "Missä vaiheessa hanke on tällä hetkellä? Voisimmeko sopia lyhyen puhelun, tai voimmeko "
            "lähettää referenssimme hallituksen käyttöön?\n\n"
            f"Ystävällisin terveisin,\n{signature}"
        )
        return {"subject": subject, "body": body}

    company = (lead.company or "").strip()
    subject = f"Yhteydenotto – {company}" if company else "Yhteydenotto"
    if recommendation == "Lähetä tarjous":
        ask = "Voimmeko lähettää teille tarjouksen?"
    else:
        ask = "Voisiko teillä olla hetki jutella tällä viikolla?"
    about = f" Otan yhteyttä yrityksen {company} asiassa." if company else ""
    body = (
        f"{_greeting(lead)}\n\n"
        f"{intro}{about}\n\n"
        f"{ask}\n\n"
        f"Ystävällisin terveisin,\n{signature}"
    )
    return {"subject": subject, "body": body}


def build_call_script(
    lead: Lead,
    *,
    sender_name: str,
    industry: str,
    ai_summary: str | None,
    recommendation: str | None,
    sender_company: str = "",
) -> str:
    who = " ".join(p for p in (lead.first_name, lead.last_name) if p) or (lead.company or "").strip()
    header = f"Soittoavaus ({who}):" if who else "Soittoavaus:"
    intro = _introduction(sender_name, sender_company)
    intro = intro[:1].lower() + intro[1:]  # follows "Hei, "
    ctx = _renovation_context(lead)
    if ctx["housing"]:
        timing = f", ajankohdaksi on mainittu {ctx['timing']}" if ctx["timing"] else ""
        return (
            f"{header}\n\n"
            f"1. Esittely: 'Hei, {intro} Soitan taloyhtiön {ctx['housing']} asiassa.'\n"
            f"2. Avaus: 'Ymmärtääkseni taloyhtiössä on suunnitteilla {ctx['phrase']}{timing}.'\n"
            "3. Kysymys: 'Missä vaiheessa hanke on? Onko kuntotutkimus tai hankesuunnittelu jo tehty, "
            "ja milloin asiasta päätetään yhtiökokouksessa?'\n"
            "4. Pyyntö: 'Saisinko lähettää referenssimme, ja voisimmeko esitellä toteutustapamme hallitukselle?'"
        )
    summary_line = _shorten_summary(ai_summary)
    question = _industry_question(industry)
    lines = [f"1. Esittely: 'Hei, {intro}'"]
    if summary_line:
        lines.append(f"{len(lines) + 1}. Avaus: '{summary_line}'")
    lines.append(f"{len(lines) + 1}. Kysymys: 'Onko teillä ajankohtainen {question}?'")
    lines.append(f"{len(lines) + 1}. Pyyntö: 'Voisimmeko sopia lyhyen tapaamisen tällä viikolla?'")
    return f"{header}\n\n" + "\n".join(lines)


def _sender_name(user: User | None) -> str:
    if user is None:
        return sender_display_name()
    org = getattr(user, "organization", None)
    if org and org.email_from_name:
        return org.email_from_name
    return user.email.split("@")[0]


def _sender_company(user: User | None, organization_id: int) -> str:
    from app.users.models import Organization

    org = getattr(user, "organization", None) if user is not None else None
    if org is None or org.id != organization_id:
        org = db.session.get(Organization, organization_id)
    return (org.name or "").strip() if org else ""


def get_playbook_data(lead: Lead, organization_id: int, user: User | None = None) -> dict:
    now = datetime.now(timezone.utc)
    recommendation = _attach_ai_recommendation(lead, organization_id, now)
    rec_type = recommendation_type(recommendation)
    industry = _resolve_industry(lead, organization_id)
    sender = _sender_name(user)
    sender_company = _sender_company(user, organization_id)
    email_template = build_email_template(
        lead,
        sender_name=sender,
        sender_company=sender_company,
        industry=industry,
        recommendation=recommendation,
    )
    call_script = build_call_script(
        lead,
        sender_name=sender,
        sender_company=sender_company,
        industry=industry,
        ai_summary=lead.ai_summary,
        recommendation=recommendation,
    )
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
        "email_template": email_template,
        "call_script": call_script,
        "sender_name": sender,
    }
