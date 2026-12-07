"""Finnish display names for stored codes (activity types, task types, ...).

The database keeps the English codes; templates and forms show these labels.
"""

from __future__ import annotations

ACTIVITY_TYPE_LABELS_FI = {
    "note": "Muistiinpano",
    "email_sent": "Sähköposti lähetetty",
    "email_opened": "Sähköposti avattu",
    "email_clicked": "Linkkiä klikattu",
    "email_reply_received": "Vastaus saapui",
    "call": "Puhelu",
    "stage_changed": "Vaihe muuttui",
    "ai_enriched": "AI-analyysi",
    "created": "Liidi luotu",
    "updated": "Liidiä muokattu",
    "archived": "Arkistoitu",
    "assigned": "Vastuuhenkilö vaihtui",
    "task_created": "Tehtävä luotu",
    "task_completed": "Tehtävä tehty",
    "task_reminder_sent": "Muistutus lähetetty",
    "sequence_enrolled": "Lisätty sekvenssiin",
    "sequence_email_sent": "Sekvenssin viesti lähetetty",
    "sequence_unenrolled": "Poistettu sekvenssistä",
    "meeting_scheduled": "Tapaaminen sovittu",
    "meeting_cancelled": "Tapaaminen peruttu",
    "proposal_sent": "Tarjous lähetetty",
    "proposal_viewed": "Tarjous avattu",
    "proposal_accepted": "Tarjous hyväksytty",
    "proposal_declined": "Tarjous hylätty",
}

TASK_TYPE_LABELS_FI = {
    "call": "Puhelu",
    "email": "Sähköposti",
    "follow_up": "Seuranta",
    "meeting": "Tapaaminen",
    "other": "Muu",
}

TASK_PRIORITY_LABELS_FI = {
    "low": "Matala",
    "normal": "Normaali",
    "high": "Korkea",
    "urgent": "Kiireellinen",
}

LEAD_STATUS_LABELS_FI = {
    "active": "Aktiivinen",
    "won": "Voitettu",
    "lost": "Hävitty",
    "archived": "Arkistoitu",
}

LEGAL_BASIS_LABELS_FI = {
    "consent": "Suostumus",
    "legitimate_interest": "Oikeutettu etu",
    "contract": "Sopimus",
}

# Activity contents written by the system in English before translation.
ACTIVITY_CONTENT_FI = {
    "Created via API": "Luotu API:n kautta",
    "Updated via API": "Päivitetty API:n kautta",
}


def _label(mapping: dict[str, str], code) -> str:
    if code is None or code == "":
        return "—"
    key = str(code).strip()
    return mapping.get(key, mapping.get(key.lower(), key.replace("_", " ").capitalize()))


def activity_type_label(code) -> str:
    return _label(ACTIVITY_TYPE_LABELS_FI, code)


def activity_content_label(content) -> str:
    if not content:
        return ""
    return ACTIVITY_CONTENT_FI.get(str(content).strip(), str(content))


def task_type_label(code) -> str:
    return _label(TASK_TYPE_LABELS_FI, code)


def task_priority_label(code) -> str:
    return _label(TASK_PRIORITY_LABELS_FI, code)


def lead_status_label(code) -> str:
    return _label(LEAD_STATUS_LABELS_FI, code)


def legal_basis_label(code) -> str:
    return _label(LEGAL_BASIS_LABELS_FI, code)


TEMPLATE_HELPERS = {
    "activity_type_label": activity_type_label,
    "activity_content_label": activity_content_label,
    "task_type_label": task_type_label,
    "task_priority_label": task_priority_label,
    "lead_status_label": lead_status_label,
    "legal_basis_label": legal_basis_label,
}
