"""Every CRM module driven through its real routes, checked from the database."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import patch

import pytest

from app.extensions import db
from app.leads.models import Activity, Lead, PipelineStage
from app.leads.services import LeadService
from tests.system_helpers import Browser, make_org, make_superadmin, ok

JSON = {"Accept": "application/json"}


@pytest.fixture
def world(app):
    org, admin, user = make_org("crm")

    class W:
        pass

    w = W()
    w.app, w.org_id, w.admin_id, w.user_id = app, org.id, admin.id, user.id
    w.admin = Browser(app, admin.email)
    w.user = Browser(app, user.email)
    w.stages = [
        s.id
        for s in PipelineStage.query.filter_by(organization_id=org.id).order_by(PipelineStage.order_index).all()
    ]
    return w


def make_lead(w, **fields):
    data = {"first_name": "Liisa", "last_name": "Liidi", "email": "liisa@example.com", "company": "As Oy Testi"}
    data.update(fields)
    lead = LeadService.create(data, w.org_id, w.admin_id, actor_role="admin")
    db.session.commit()
    return lead.id


def lead(lead_id) -> Lead:
    return db.session.get(Lead, lead_id)


# --- leads -------------------------------------------------------------------


def test_lead_form_create_edit_and_archive(world):
    ok(world.admin.get("/leads/new"))
    ok(
        world.admin.post(
            "/leads",
            data={"first_name": "Uusi", "last_name": "Asiakas", "email": "uusi@example.com", "company": "Uusi Oy",
                  "stage_id": world.stages[0], "assigned_to": world.user_id, "source": "manual",
                  "tags": "lukko, putki", "deal_value": "1200.50"},
        ),
        302,
    )
    row = Lead.query.filter_by(organization_id=world.org_id, email="uusi@example.com").one()
    assert row.assigned_to == world.user_id and row.tags == ["lukko", "putki"]
    assert Decimal(str(row.deal_value)) == Decimal("1200.50")
    lid = row.id

    assert "Uusi Oy" in ok(world.admin.get(f"/leads/{lid}/edit")).get_data(as_text=True)
    ok(
        world.admin.post(
            f"/leads/{lid}",
            data={"first_name": "Muutettu", "email": "uusi@example.com", "company": "Uusi Oy",
                  "stage_id": world.stages[1], "assigned_to": 0, "source": "manual"},
        ),
        302,
    )
    assert lead(lid).first_name == "Muutettu" and lead(lid).stage_id == world.stages[1]
    assert lead(lid).assigned_to is None


def test_archive_button_on_the_lead_page_archives(world):
    """The button is a plain form POST with _method=DELETE."""
    import re

    lid = make_lead(world)
    page = ok(world.admin.get(f"/leads/{lid}")).get_data(as_text=True)
    form = re.search(r'<form[^>]*action="([^"]+)"[^>]*>(?:(?!</form>).)*name="_method" value="DELETE"', page, re.S)
    assert form, "archive form missing"
    ok(world.admin.post(form.group(1).replace("&amp;", "&"), data={"_method": "DELETE"}), 302)
    row = lead(lid)
    assert row.status == "archived"
    # and it must not be mistaken for an edit that blanks the lead
    assert (row.first_name, row.company) == ("Liisa", "As Oy Testi")


def test_archive_form_is_denied_for_plain_users(world):
    lid = make_lead(world)
    ok(world.user.post(f"/leads/{lid}", data={"_method": "DELETE"}), 403)
    ok(world.user.delete(f"/leads/{lid}"), 403)
    row = lead(lid)
    assert row.status != "archived" and row.first_name == "Liisa"


def test_lead_json_update_and_delete(world):
    lid = make_lead(world)
    ok(world.admin.put(f"/leads/{lid}", json={"phone": "0401112222"}))
    assert lead(lid).phone == "0401112222"
    ok(world.admin.delete(f"/leads/{lid}"))
    assert lead(lid).status == "archived"


def test_invalid_lead_form_shows_the_form_again(world):
    lid = make_lead(world)
    bad = {"first_name": "X", "score": "999", "stage_id": world.stages[0], "assigned_to": 0, "source": "manual"}
    ok(world.admin.post("/leads", data=bad), 400)
    ok(world.admin.post(f"/leads/{lid}", data=bad), 400)
    assert lead(lid).first_name == "Liisa"


def test_lead_stage_note_tasks_and_preview(world):
    lid = make_lead(world)
    ok(world.user.patch(f"/leads/{lid}/stage", json={"stage_id": world.stages[2]}))
    assert lead(lid).stage_id == world.stages[2]
    ok(world.user.post(f"/leads/{lid}/note", data={"content": "Soitin, palaa asiaan"}), 302)
    assert Activity.query.filter_by(lead_id=lid, type="note").one().content == "Soitin, palaa asiaan"

    due = (datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")
    ok(
        world.user.post(
            f"/leads/{lid}/tasks",
            data={"title": "Soita", "type": "call", "priority": "high", "due_date": due,
                  "assigned_to": world.user_id},
        ),
        302,
    )
    ok(
        world.user.post(
            f"/leads/{lid}/tasks",
            json={"title": "Maili", "due_date": due + ":00+00:00", "assigned_to": world.user_id},
        ),
        201,
    )
    tasks = ok(world.user.get(f"/leads/{lid}/tasks", headers=JSON)).get_json()["data"]["tasks"]
    assert {t["title"] for t in tasks} >= {"Soita", "Maili"}

    preview = ok(world.user.get(f"/api/leads/{lid}/preview")).get_json()["data"]
    assert preview["company"] == "As Oy Testi"
    page = ok(world.user.get(f"/leads/{lid}")).get_data(as_text=True)
    assert "Soitin, palaa asiaan" in page
    ok(world.user.post(f"/leads/{lid}/predict"), 302)


@pytest.mark.parametrize("bad", ["abc", "999999", [1], True])
def test_bad_stage_values_are_rejected_cleanly(world, bad):
    lid = make_lead(world)
    before = lead(lid).stage_id
    if bad is True:
        before = world.stages[0]
        bad = {"x": 1}
    ok(world.user.patch(f"/leads/{lid}/stage", json={"stage_id": bad}), 400)
    assert lead(lid).stage_id == before


def test_bulk_actions(world):
    ids = [make_lead(world, email=f"b{i}@example.com") for i in range(3)]
    ok(world.admin.post("/leads/bulk", json={"action": "assign", "lead_ids": ids, "assigned_to": world.user_id}))
    ok(world.admin.post("/leads/bulk", json={"action": "change_stage", "lead_ids": ids, "stage_id": world.stages[1]}))
    assert {(lead(i).assigned_to, lead(i).stage_id) for i in ids} == {(world.user_id, world.stages[1])}
    csv = ok(world.admin.post("/leads/bulk", data={"action": "export", "lead_ids": ",".join(map(str, ids))}))
    assert "b1@example.com" in csv.get_data(as_text=True)
    ok(world.user.post("/leads/bulk", json={"action": "archive", "lead_ids": ids}), 403)
    ok(world.admin.post("/leads/bulk", json={"action": "archive", "lead_ids": ids}))
    assert {lead(i).status for i in ids} == {"archived"}


@pytest.mark.parametrize(
    "body",
    [
        {"action": "archive", "lead_ids": "a,b"},
        {"action": "archive", "lead_ids": ["a"]},
        {"action": "bogus", "lead_ids": [1]},
        {"action": "assign", "lead_ids": [1], "assigned_to": "abc"},
        {"action": "change_stage", "lead_ids": [1], "stage_id": "abc"},
    ],
)
def test_invalid_bulk_input_is_rejected_cleanly(world, body):
    make_lead(world)
    ok(world.admin.post("/leads/bulk", json=body), 400)


def test_search_export_and_gdpr(world):
    lid = make_lead(world, company="As Oy Haettava")
    found = ok(world.user.get("/api/search?q=haettava")).get_json()["data"]["leads"]
    assert [r["id"] for r in found] == [lid]
    assert "As Oy Haettava" in ok(world.user.get("/leads/export")).get_data(as_text=True)
    assert "As Oy Haettava" in ok(world.user.get("/leads?search=haettava")).get_data(as_text=True)
    ok(world.user.get(f"/leads/{lid}/export"))
    ok(world.admin.get(f"/leads/{lid}/meetings"))
    ok(world.admin.get(f"/leads/{lid}/proposals"))


# --- tasks, companies, contacts ----------------------------------------------


def test_tasks_create_and_complete(world):
    from app.tasks.models import Task

    due = (datetime.now(timezone.utc) + timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M")
    ok(
        world.user.post("/tasks", data={"title": "Pikatehtävä", "type": "call", "priority": "normal", "due_date": due}),
        302,
    )
    ok(world.user.post("/tasks", json={"title": "Json-tehtävä"}), 201)
    ok(world.user.post("/tasks", json={"title": "Väärä", "lead_id": "abc"}), 400)
    ok(world.user.post("/tasks", json={"title": "Väärä", "due_date": "ei-päivä"}), 400)
    rows = {t.title: t for t in Task.query.filter_by(organization_id=world.org_id).all()}
    assert set(rows) == {"Pikatehtävä", "Json-tehtävä"}
    tid = rows["Pikatehtävä"].id
    ok(world.user.patch(f"/tasks/{tid}/complete"))
    assert db.session.get(Task, tid).status == "completed"
    for tab in ("today", "overdue", "week", "all", "completed"):
        ok(world.user.get(f"/tasks?tab={tab}"))


def test_companies_and_contacts(world):
    from app.companies.models import Company, Contact

    ok(world.user.get("/companies/new"))
    ok(
        world.user.post("/companies/new", data={"name": "Isännöinti Oy", "type": "prospect", "region": "Uusimaa"}),
        302,
    )
    cid = Company.query.filter_by(organization_id=world.org_id, name="Isännöinti Oy").one().id
    ok(world.user.get("/contacts/new"))
    ok(
        world.user.post(
            "/contacts/new", data={"first_name": "Kaisa", "email": "kaisa@example.com", "company_id": cid}
        ),
        302,
    )
    assert Contact.query.filter_by(organization_id=world.org_id, first_name="Kaisa").one().company_id == cid
    assert "Kaisa" in ok(world.user.get("/contacts")).get_data(as_text=True)
    assert "Isännöinti Oy" in ok(world.user.get("/companies")).get_data(as_text=True)
    ok(world.user.get(f"/companies/{cid}"))
    ok(world.admin.post(f"/companies/{cid}/delete"), 302)
    assert db.session.get(Company, cid) is None
    ok(world.user.get("/contacts"))


# --- proposals ---------------------------------------------------------------


def _proposal(w, lid):
    from app.proposals.models import Proposal

    items = [{"description": "Lukitus", "quantity": 2, "unit_price": "100.00"}]
    ok(w.admin.post("/proposals", json={"lead_id": lid, "title": "Tarjous A", "line_items": items}, headers=JSON))
    return Proposal.query.filter_by(organization_id=w.org_id, title="Tarjous A").one()


def test_proposal_lifecycle_to_acceptance(world):
    from app.proposals.models import Proposal

    lid = make_lead(world)
    pid = _proposal(world, lid).id
    ok(world.admin.get(f"/proposals/{pid}"))
    ok(
        world.admin.put(
            f"/proposals/{pid}",
            json={"title": "Tarjous B", "tax_percent": 25.5,
                  "line_items": [{"description": "Lukitus", "quantity": 3, "unit_price": "100.00"}]},
            headers=JSON,
        )
    )
    row = db.session.get(Proposal, pid)
    assert row.title == "Tarjous B" and row.subtotal == Decimal("300.00") and row.total == Decimal("376.50")

    assert "Tarjous B" in ok(world.admin.get(f"/proposals/{pid}/preview")).get_data(as_text=True)
    ok(world.admin.get(f"/proposals/{pid}/pdf"))
    ok(world.admin.post(f"/proposals/{pid}/duplicate"), 302)
    assert Proposal.query.filter_by(organization_id=world.org_id).count() == 2

    ok(world.admin.post(f"/proposals/{pid}/send"), 302)
    row = db.session.get(Proposal, pid)
    assert row.status == "sent" and row.view_token
    token = row.view_token

    public = Browser(world.app)
    assert "Tarjous B" in ok(public.get(f"/p/{token}")).get_data(as_text=True)
    ok(public.get(f"/p/{token}/pdf"))
    ok(public.post(f"/p/{token}/accept", data={"signature_name": ""}), 302)
    assert db.session.get(Proposal, pid).status != "accepted"
    ok(public.post(f"/p/{token}/accept", data={"signature_name": "Matti Meikäläinen"}), 302)
    assert db.session.get(Proposal, pid).status == "accepted"
    ok(public.get(f"/p/{token}"))
    # an accepted proposal can be neither declined nor edited
    ok(public.post(f"/p/{token}/decline", data={"reason": "x"}), 302)
    world.admin.put(f"/proposals/{pid}", json={"title": "Muutos jälkikäteen"}, headers=JSON)
    row = db.session.get(Proposal, pid)
    assert row.status == "accepted" and row.title == "Tarjous B"
    ok(public.get("/p/does-not-exist"), 404)


def test_proposal_decline_and_delete(world):
    from app.proposals.models import Proposal

    lid = make_lead(world)
    pid = _proposal(world, lid).id
    ok(world.admin.post(f"/proposals/{pid}/send"), 302)
    token = db.session.get(Proposal, pid).view_token
    ok(Browser(world.app).post(f"/p/{token}/decline", data={"reason": "Liian kallis"}), 302)
    assert db.session.get(Proposal, pid).status == "declined"

    ok(world.admin.post("/proposals", data={"lead_id": lid, "title": "Luonnos", "line_items": "[]"}), 302)
    draft = Proposal.query.filter_by(title="Luonnos").one().id
    ok(world.admin.delete(f"/proposals/{draft}"), 302)
    assert db.session.get(Proposal, draft) is None


@pytest.mark.parametrize(
    "kwargs",
    [
        {"data": {"lead_id": "1", "line_items": "not json"}},
        {"json": {"lead_id": "abc"}},
        {"json": {"lead_id": 1, "valid_until": "not-a-date"}},
        {"json": {"lead_id": 1, "tax_percent": "abc"}},
        {"json": {"lead_id": 1, "line_items": [{"description": "x", "quantity": "abc", "unit_price": 1}]}},
    ],
)
def test_invalid_proposal_input_is_rejected_cleanly(world, kwargs):
    make_lead(world)
    ok(world.admin.post("/proposals", **kwargs), 302, 400)


def test_proposal_settings(world):
    from app.tasks.settings import get_organization_settings

    ok(world.admin.get("/settings/proposals"))
    ok(
        world.admin.post(
            "/settings/proposals",
            data={"proposal_default_valid_days": 14, "proposal_default_tax_percent": "25.5",
                  "proposal_move_lead_to_won_on_accept": "y"},
        ),
        302,
    )
    s = get_organization_settings(world.org_id)
    assert s.proposal_default_valid_days == 14 and Decimal(str(s.proposal_default_tax_percent)) == Decimal("25.5")


# --- sequences ---------------------------------------------------------------


def test_sequence_lifecycle(world):
    from app.sequences.models import EmailSequence, EmailSequenceEnrollment, EmailSequenceStep

    lid = make_lead(world)
    ok(world.admin.post("/sequences", json={"name": "Lukkosarja", "trigger_type": "manual"}), 201)
    sid = EmailSequence.query.filter_by(organization_id=world.org_id).one().id
    ok(world.admin.post("/sequences", json={"name": ""}), 400)
    for i in (0, 1):
        ok(
            world.admin.post(
                f"/sequences/{sid}/steps",
                json={"subject_template": f"Hei {i}", "body_html_template": "<p>Hei {{first_name}}</p>", "delay_days": i},
            ),
            201,
        )

    def step_ids():
        rows = EmailSequenceStep.query.filter_by(sequence_id=sid).order_by(EmailSequenceStep.order_index)
        return [s.id for s in rows]

    steps = step_ids()
    assert len(steps) == 2
    ok(world.admin.put(f"/sequences/{sid}/steps/{steps[0]}", json={"subject_template": "Muutettu"}))
    assert db.session.get(EmailSequenceStep, steps[0]).subject_template == "Muutettu"
    ok(world.admin.post(f"/sequences/{sid}/steps/reorder", json={"step_ids": steps[::-1]}))
    assert step_ids() == steps[::-1]
    ok(world.admin.put(f"/sequences/{sid}", json={"is_active": True}))
    ok(world.admin.get(f"/sequences/{sid}", headers=JSON))
    ok(world.admin.get(f"/sequences/{sid}/builder"))
    ok(world.admin.get(f"/sequences/{sid}/stats"))

    ok(world.admin.post(f"/leads/{lid}/sequences/enroll", json={"sequence_id": sid}), 201)
    enrollment = EmailSequenceEnrollment.query.filter_by(lead_id=lid).one().id
    listed = ok(world.admin.get(f"/leads/{lid}/sequences")).get_json()["data"]["enrollments"]
    assert len(listed) == 1
    ok(world.admin.post(f"/leads/{lid}/sequences/unenroll", json={"enrollment_id": enrollment}))
    assert db.session.get(EmailSequenceEnrollment, enrollment).status != "active"

    ok(world.admin.delete(f"/sequences/{sid}/steps/{steps[1]}"))
    assert EmailSequenceStep.query.filter_by(sequence_id=sid).count() == 1
    ok(world.admin.delete(f"/sequences/{sid}"))
    assert db.session.get(EmailSequence, sid) is None


def test_invalid_enrollment_ids_are_rejected_cleanly(world):
    lid = make_lead(world)
    ok(world.admin.post(f"/leads/{lid}/sequences/enroll", json={"sequence_id": "abc"}), 400)
    ok(world.admin.post(f"/leads/{lid}/sequences/unenroll", json={"enrollment_id": "abc"}), 400)


# --- automations -------------------------------------------------------------


def test_automation_lifecycle_and_execution(world):
    from app.automations.models import Automation

    ok(world.admin.get("/automations/new"))
    actions = json.dumps([{"action_type": "add_tag", "action_config": {"tag": "kuuma"}}])
    ok(
        world.admin.post(
            "/automations/new",
            data={"name": "Tagaa", "is_active": "on", "trigger_type": "lead_created", "actions_json": actions},
        ),
        302,
    )
    aid = Automation.query.filter_by(organization_id=world.org_id, name="Tagaa").one().id
    ok(world.admin.get(f"/automations/{aid}/edit"))

    ok(
        world.admin.post(
            "/leads",
            data={"first_name": "Auto", "company": "Auto Oy", "email": "auto@example.com",
                  "stage_id": world.stages[0], "assigned_to": 0, "source": "manual"},
        ),
        302,
    )
    assert "kuuma" in (Lead.query.filter_by(email="auto@example.com").one().tags or [])
    ok(world.admin.get(f"/automations/{aid}/logs"))

    ok(
        world.admin.post(
            f"/automations/{aid}/edit",
            data={"name": "Tagaa 2", "is_active": "on", "trigger_type": "lead_created", "actions_json": actions},
        ),
        302,
    )
    assert db.session.get(Automation, aid).name == "Tagaa 2"
    ok(world.admin.post(f"/automations/{aid}/toggle"), 302)
    assert db.session.get(Automation, aid).is_active is False
    assert "Tagaa 2" in ok(world.admin.get("/automations")).get_data(as_text=True)


@pytest.mark.parametrize(
    "form",
    [
        {"trigger_type": "lead_score_changed", "threshold": "abc"},
        {"trigger_type": "lead_created", "min_score": "abc"},
        {"trigger_type": "lead_created", "actions_json": '["x"]'},
        {"trigger_type": "lead_created", "actions_json": "{}"},
        {"trigger_type": "lead_created", "actions_json": "5"},
        {"trigger_type": "bogus"},
    ],
)
def test_invalid_automation_input_is_rejected_cleanly(world, form):
    ok(world.admin.post("/automations/new", data={"name": "Rikki", "is_active": "on", **form}), 200, 302, 400)


# --- web forms ---------------------------------------------------------------


def test_web_form_lifecycle_and_public_submission(world):
    from app.forms.models import WebForm

    ok(world.admin.post("/forms", data={"name": "Yhteydenotto", "title": "Ota yhteyttä"}), 302)
    form = WebForm.query.filter_by(organization_id=world.org_id).one()
    fid, token, fields = form.id, form.form_token, form.fields
    ok(world.admin.get(f"/forms/{fid}/edit"))
    ok(world.admin.put(f"/forms/{fid}", json={"title": "Pyydä tarjous"}, headers=JSON))
    assert db.session.get(WebForm, fid).title == "Pyydä tarjous"
    ok(
        world.admin.post(
            f"/forms/{fid}",
            data={"name": "Yhteydenotto", "title": "Tarjouspyyntö", "is_active": "1",
                  "fields_json": json.dumps(fields)},
        ),
        302,
    )
    assert db.session.get(WebForm, fid).title == "Tarjouspyyntö"
    ok(world.admin.get(f"/forms/{fid}/embed-code"))
    ok(world.admin.get(f"/forms/{token}/embed"))

    public = Browser(world.app)
    assert ok(public.get(f"/api/public/forms/{token}")).get_json()["success"] is True
    payload = {"first_name": "Veera", "last_name": "V", "email": "veera@example.com", "company": "As Oy Veera",
               "phone": "0401234567", "gdpr_consent": True, "message": "Hei"}
    ok(public.post(f"/api/public/forms/{token}/submit", json=payload), 200, 201)
    assert Lead.query.filter_by(organization_id=world.org_id, email="veera@example.com").count() == 1
    assert "veera@example.com" in ok(world.admin.get(f"/forms/{fid}/submissions")).get_data(as_text=True)

    ok(world.user.delete(f"/forms/{fid}"), 403)
    ok(world.admin.post(f"/forms/{fid}/delete"), 302)
    ok(public.get(f"/api/public/forms/{token}"), 404)


# --- webhooks, API keys, email templates, notifications, privacy ------------


def test_webhook_endpoint_lifecycle(world):
    from app.webhooks.models import WEBHOOK_PROVIDERS, WebhookDelivery, WebhookEndpoint

    data = {"name": "Kanava", "provider": WEBHOOK_PROVIDERS[0], "url": "https://example.com/hook", "secret": "s",
            "is_active": "y", "events": ["lead.created"]}
    ok(world.admin.post("/settings/webhooks", data=data), 302)
    eid = WebhookEndpoint.query.filter_by(organization_id=world.org_id).one().id
    ok(world.admin.get("/settings/webhooks"))
    ok(world.admin.get(f"/settings/webhooks/{eid}/edit"))
    ok(world.admin.post(f"/settings/webhooks/{eid}", data={**data, "name": "Kanava 2"}), 302)
    assert db.session.get(WebhookEndpoint, eid).name == "Kanava 2"

    with patch("requests.sessions.Session.request", side_effect=OSError("offline")):
        ok(world.admin.post(f"/settings/webhooks/{eid}/test"), 302)
        ok(world.admin.get(f"/settings/webhooks/{eid}/deliveries"))
        delivery = WebhookDelivery.query.filter_by(endpoint_id=eid).first()
        assert delivery is not None and delivery.status != "delivered"
        ok(world.admin.post(f"/settings/webhooks/deliveries/{delivery.id}/retry"), 302)
    ok(world.admin.post(f"/settings/webhooks/{eid}/delete"), 302)
    assert db.session.get(WebhookEndpoint, eid) is None


def test_org_api_key_lifecycle(world):
    from app.api.models import APIKey

    ok(world.user.get("/settings/api-keys"), 403)
    ok(world.admin.post("/settings/api-keys", data={"name": "n8n"}), 302)
    ok(world.admin.get("/settings/api-keys"))
    key = ok(world.admin.post("/settings/api-keys/reveal-latest")).get_json()["data"]["api_key"]
    ok(world.admin.post("/settings/api-keys/reveal-latest"), 404)  # shown once only

    auth = {"Authorization": f"Bearer {key}"}
    api = Browser(world.app)
    assert len(ok(api.get("/api/v1/pipeline/stages", headers=auth)).get_json()["data"]["stages"]) == 6
    lid = make_lead(world)
    assert ok(api.get(f"/api/v1/leads/{lid}", headers=auth)).get_json()["data"]["lead"]["id"] == lid

    key_id = APIKey.query.filter_by(organization_id=world.org_id).one().id
    ok(world.admin.delete(f"/settings/api-keys/{key_id}"), 302)
    ok(api.get("/api/v1/pipeline/stages", headers=auth), 401)


def test_api_custom_fields_and_segments(world):
    from app.api.services import create_api_key

    _k, key = create_api_key(world.org_id, "api", created_by=world.admin_id, test_mode=True)
    db.session.commit()
    auth = {"Authorization": f"Bearer {key}"}
    api = Browser(world.app)
    make_lead(world, company="As Oy Segmentti")

    field = ok(
        api.post(
            "/api/v1/custom-fields",
            headers=auth,
            json={"key": "kerrokset", "name": "kerrokset", "label": "Kerrokset", "field_key": "kerrokset",
                  "field_type": "number", "entity_type": "lead"},
        ),
        201,
    ).get_json()["data"]["custom_field"]
    assert len(ok(api.get("/api/v1/custom-fields", headers=auth)).get_json()["data"]["custom_fields"]) == 1
    ok(api.patch(f"/api/v1/custom-fields/{field['id']}", headers=auth, json={"label": "Kerrosluku"}))
    ok(api.delete(f"/api/v1/custom-fields/{field['id']}", headers=auth))
    ok(api.delete(f"/api/v1/custom-fields/{field['id']}", headers=auth), 404)

    rule = [{"field": "company", "operator": "contains", "value": "Segmentti"}]
    filters = {"operator": "AND", "logic": "AND", "rules": rule, "conditions": rule}
    seg = ok(
        api.post("/api/v1/segments", headers=auth, json={"name": "Seg", "filters": filters}), 201
    ).get_json()["data"]["segment"]
    assert len(ok(api.get("/api/v1/segments", headers=auth)).get_json()["data"]["segments"]) == 1
    ok(api.get(f"/api/v1/segments/{seg['id']}", headers=auth))
    ok(api.patch(f"/api/v1/segments/{seg['id']}", headers=auth, json={"name": "Seg 2"}))
    assert len(ok(api.get(f"/api/v1/segments/{seg['id']}/leads", headers=auth)).get_json()["data"]["leads"]) == 1
    ok(api.delete(f"/api/v1/segments/{seg['id']}", headers=auth))
    ok(api.get(f"/api/v1/segments/{seg['id']}", headers=auth), 404)


def test_email_templates(world):
    from app.email.models import EmailTemplate

    ok(world.admin.get("/settings/email-templates"))
    ok(world.admin.get("/settings/email-templates/new"))
    data = {"name": "Oma pohja", "subject_template": "Hei", "body_html_template": "<p>Moi</p>"}
    ok(world.user.post("/settings/email-templates", data=data), 403)
    ok(world.admin.post("/settings/email-templates", data=data), 302)
    tid = EmailTemplate.query.filter_by(organization_id=world.org_id).one().id
    ok(world.admin.get(f"/settings/email-templates/{tid}/edit"))
    ok(world.admin.post(f"/settings/email-templates/{tid}/edit", data={**data, "name": "Muutettu"}), 302)
    assert db.session.get(EmailTemplate, tid).name == "Muutettu"
    ok(world.admin.get(f"/settings/email-templates/{tid}/preview"))
    ok(world.admin.post(f"/settings/email-templates/{tid}"), 302)
    assert db.session.get(EmailTemplate, tid) is None


def test_email_domain_when_mailgun_is_unreachable(world):
    with patch("requests.sessions.Session.request", side_effect=OSError("offline")):
        ok(world.admin.post("/settings/email/domain/register"), 302)
        ok(world.admin.post("/settings/email/domain/verify"), 302)


def test_notifications(world):
    from app.notifications.models import Notification

    n = Notification(organization_id=world.org_id, user_id=world.user_id, type="system", title="Uusi liidi", message="Viesti")
    db.session.add(n)
    db.session.commit()
    nid = n.id
    ok(world.user.get("/api/notifications"))
    ok(world.admin.post(f"/api/notifications/{nid}/read"), 404)  # someone else's
    ok(world.user.post(f"/api/notifications/{nid}/read"))
    assert db.session.get(Notification, nid).is_read is True
    ok(world.user.post("/api/notifications/read-all"))


def test_privacy_settings_and_org_export(world, tmp_path):
    from app.gdpr import jobs, models
    from app.tasks.settings import get_organization_settings

    ok(world.admin.get("/settings/privacy"))
    ok(
        world.admin.post(
            "/settings/privacy",
            data={"gdpr_default_legal_basis": "legitimate_interest", "gdpr_retention_days": "365",
                  "data_controller_name": "Testi Oy", "data_controller_email": "tietosuoja@example.com",
                  "privacy_policy_url": "https://example.com/ts"},
        ),
        302,
    )
    s = get_organization_settings(world.org_id)
    assert s.gdpr_retention_days == 365 and s.data_controller_name == "Testi Oy"

    ok(world.admin.get("/settings/export"))
    make_lead(world)
    ok(world.admin.post("/settings/export/request"), 302)
    with patch("app.gdpr.jobs.mail.send"):
        assert jobs.gdpr_export_processor() == 1
    request_model = next(m for n, m in vars(models).items() if n.endswith("ExportRequest"))
    row = request_model.query.one()
    path, token = row.file_path, row.download_token
    try:
        response = ok(world.admin.get(f"/settings/export/download/{token}"))
        assert len(response.data) > 0
        response.close()
    finally:
        import os

        if path and os.path.exists(path):
            os.remove(path)
    assert jobs.monthly_gdpr_retention() == 0


def test_calendar_settings_without_a_connection(world):
    lid = make_lead(world)
    ok(world.user.get("/settings/calendar"))
    for provider in ("google", "microsoft"):
        ok(world.user.get(f"/settings/calendar/connect/{provider}"), 302)
        ok(world.user.get(f"/settings/calendar/callback/{provider}?error=denied"), 302)
        ok(world.user.get(f"/settings/calendar/callback/{provider}"), 302)
        ok(world.user.get(f"/settings/calendar/callback/{provider}?code=x&state=forged"), 302)
    start = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    ok(world.user.post(f"/leads/{lid}/meetings/schedule", json={"title": "T", "start_at": start}), 200, 400)


@pytest.mark.parametrize(
    "body",
    [{"title": "T"}, {"title": "T", "start_at": "huomenna"},
     {"title": "T", "start_at": "2027-01-01T10:00", "duration_minutes": "abc"}],
)
def test_invalid_meeting_input_is_rejected_cleanly(world, body):
    lid = make_lead(world)
    ok(world.user.post(f"/leads/{lid}/meetings/schedule", json=body), 400)


def test_reports_and_dashboards(world):
    make_lead(world)
    for path in ("/dashboard", "/api/dashboard/metrics", "/api/dashboard/today",
                 "/api/dashboard/pipeline-distribution", "/api/dashboard/ai-worklist", "/api/ai/alerts",
                 "/reports/export?type=pipeline", "/reports/export?type=source", "/reports/export?type=team",
                 "/reports/export?type=ai", "/reports/forecast", "/settings/team", "/settings/leads",
                 "/settings/email", "/leads/pipeline"):
        ok(world.admin.get(path))


def test_logout_ends_the_session(world):
    ok(world.user.get("/leads/"))
    ok(world.user.get("/auth/logout"), 302)
    ok(world.user.get("/leads/"), 302)


def test_superadmin_org_api_key_and_predictions(app, world):
    from app.api.models import APIKey
    from app.users.models import Organization

    sa = Browser(app, make_superadmin().email)
    ok(sa.post("/admin/organizations", data={"name": "Uusi Org", "slug": "uusi-org"}), 302)
    assert Organization.query.filter_by(slug="uusi-org").count() == 1
    ok(sa.post("/admin/api-keys", data={"organization_id": world.org_id, "name": "admin-avain"}), 302)
    ok(sa.post("/admin/api-keys/reveal-latest"))
    kid = APIKey.query.filter_by(organization_id=world.org_id).one().id
    ok(sa.delete(f"/admin/api-keys/{kid}"), 302)
    ok(sa.post(f"/admin/predictions/run-batch?organization_id={world.org_id}"), 302)
    ok(world.admin.post("/admin/predictions/run-batch"), 302)
    ok(world.admin.post("/admin/organizations", data={"name": "Ei", "slug": "ei"}), 403)
