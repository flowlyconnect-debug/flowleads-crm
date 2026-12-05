"""Phase-1 fixes from docs/KEHITYSRAPORTTI_2026-12.md: the lead's sales texts,
name, enrichment state, auto-task due dates and Finnish labels."""

from datetime import datetime, timedelta, timezone

from app.extensions import db
from app.leads.models import Lead
from app.leads.playbook import build_call_script, build_email_template, get_playbook_data
from app.leads.services import LeadService
from app.tasks.models import Task
from app.tasks.services import business_days_ahead, first_contact_task_title
from app.core.permissions import TWO_FA_SESSION_KEY
from app.users.services import create_organization, create_user

PASSWORD = "securepassword1"


def make_org(slug):
    org = create_organization(f"Org {slug}", slug)
    db.session.flush()
    admin = create_user(f"admin@{slug}.fi", PASSWORD, role="admin", organization_id=org.id)
    admin.totp_enabled = True
    db.session.commit()
    return org, admin, None


def _page(app, email, path):
    client = app.test_client()
    response = client.post("/auth/login", data={"email": email, "password": PASSWORD})
    assert response.status_code == 302
    with client.session_transaction() as sess:
        sess[TWO_FA_SESSION_KEY] = True
    return client.get(path).get_data(as_text=True)

CATALOGUE_META = {
    "taloyhtio": "As Oy Tampereen Kuusikko",
    "remonttityyppi": "Putkiremontti",
    "remontin_ajankohta": "2027",
    "osoite": "Kuusikatu 3",
    "kaupunki": "Tampere",
}


def _catalogue_lead(org_id, user_id, **extra):
    data = {
        "company": "Isännöinti Kaleva Oy",
        "title": "Isännöitsijä",
        "email": "toimisto@kaleva.example",
        "phone": "+358401112233",
        "source": "import",
        "source_ref": f"test-{org_id}-{extra.pop('ref', 1)}",
    } | extra
    from app.api.services import upsert_lead

    lead, _ = upsert_lead(org_id, data | {"metadata": dict(CATALOGUE_META)}, match_by_email=False)
    db.session.commit()
    return lead


def test_catalogue_lead_is_named_after_housing_company(app):
    with app.app_context():
        org, admin, _ = make_org("names")
        lead = _catalogue_lead(org.id, admin.id)
        assert lead.target_name == "As Oy Tampereen Kuusikko – Putkiremontti 2027"
        assert lead.contact_label == "Isännöinti Kaleva Oy"

        plain = LeadService.create({"company": "Acme Oy", "first_name": "Liisa"}, org.id, admin.id, actor_role="admin")
        assert plain.target_name == "Acme Oy"
        assert plain.contact_label == "Liisa"


def test_catalogue_email_is_about_the_renovation_in_customers_name(app):
    with app.app_context():
        org, admin, _ = make_org("pbtext")
        lead = _catalogue_lead(org.id, admin.id)
        data = get_playbook_data(lead, org.id, admin)
        email = data["email_template"]
        text = email["subject"] + email["body"] + data["call_script"]

        assert "Flowly" not in text
        assert "AI-automaatio" not in text
        assert "digitalisaatio" not in text
        assert "Hei Hei" not in email["body"]
        assert email["body"].startswith("Hei,")
        assert email["subject"] == "Putkiremontti – As Oy Tampereen Kuusikko"
        assert "As Oy Tampereen Kuusikko, Kuusikatu 3, Tampere" in email["body"]
        assert "putkiremontti (arvioitu ajankohta 2027)" in email["body"]
        assert org.name in email["body"]
        assert "yhtiökokouksessa" in data["call_script"]
        assert "'Hei, olen " in data["call_script"]


def test_manual_lead_email_has_no_vendor_pitch(app):
    with app.app_context():
        org, admin, _ = make_org("pbmanual")
        lead = LeadService.create({"company": "Nokia Oy", "first_name": "Liisa"}, org.id, admin.id, actor_role="admin")
        email = build_email_template(lead, sender_name="Matti", sender_company="Remonttiexpertit Oy",
                                     industry="", recommendation=None)
        assert email["body"].startswith("Hei Liisa,")
        assert "Olen Matti yrityksestä Remonttiexpertit Oy." in email["body"]
        assert "Flowly" not in email["body"]
        script = build_call_script(lead, sender_name="Matti", sender_company="Remonttiexpertit Oy",
                                   industry="", ai_summary=None, recommendation=None)
        assert "Flowly" not in script
        assert "2. Kysymys" in script  # no empty summary step


def test_stalled_enrichment_is_not_shown_as_running(app):
    with app.app_context():
        org, admin, _ = make_org("stall")
        lead = _catalogue_lead(org.id, admin.id)
        lead.ai_enrichment_status = "pending"
        db.session.commit()
        assert not lead.ai_enrichment_stalled

        old = datetime.now(timezone.utc) - timedelta(hours=1)
        db.session.query(Lead).filter_by(id=lead.id).update({"updated_at": old})
        db.session.commit()
        db.session.expire_all()
        lead = db.session.get(Lead, lead.id)
        assert lead.ai_enrichment_stalled

        html = _page(app, admin.email, f"/leads/{lead.id}")
        assert "Analysoidaan…" not in html
        assert "AI analysoi liidiä" not in html
        assert "Analyysi ei valmistunut ajoissa" in html


def test_business_days_skip_the_weekend():
    friday = datetime(2026, 12, 4, 10, 0, tzinfo=timezone.utc)
    assert business_days_ahead(1, now=friday).date().isoformat() == "2026-12-07"
    thursday = datetime(2026, 12, 3, 10, 0, tzinfo=timezone.utc)
    assert business_days_ahead(1, now=thursday).date().isoformat() == "2026-12-04"


def test_first_contact_task_names_the_target(app):
    with app.app_context():
        org, admin, _ = make_org("tasktitle")
        lead = _catalogue_lead(org.id, admin.id)
        assert first_contact_task_title(lead) == (
            "Soita isännöitsijälle: As Oy Tampereen Kuusikko – Putkiremontti 2027"
        )
        task = Task.query.filter_by(lead_id=lead.id).first()
        assert task is not None and task.title.startswith("Soita isännöitsijälle")
        assert task.due_date.astimezone(timezone.utc).weekday() < 5 or task.due_date.weekday() < 5


def test_lead_page_shows_finnish_labels(app):
    with app.app_context():
        org, admin, _ = make_org("labels")
        lead = _catalogue_lead(org.id, admin.id, gdpr_legal_basis="legitimate_interest")
        html = _page(app, admin.email, f"/leads/{lead.id}")
        for english in ("task_created", "Liidin status", ">Title<", ">Priority<", ">Due date<", "Enriching"):
            assert english not in html, english
        assert "Liidi luotu" in html or "Tehtävä luotu" in html
        assert "As Oy Tampereen Kuusikko – Putkiremontti 2027" in html


def test_new_lead_page_title_is_finnish(app):
    with app.app_context():
        org, admin, _ = make_org("newlead")
        html = _page(app, admin.email, "/leads/new")
        assert "New lead" not in html
        assert "Uusi liidi" in html
