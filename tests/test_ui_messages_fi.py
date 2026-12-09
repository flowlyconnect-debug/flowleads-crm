"""Findings of the main system test 8.12.2026 (docs/JARJESTELMATESTI_MAIN_2026-12-08.md):
honest proposal send message (M1) and Finnish error texts in the web UI."""

from __future__ import annotations

import html
import re
from unittest.mock import patch

from app.extensions import db
from app.leads.services import get_default_stage
from app.proposals.models import Proposal
from app.proposals.services import ProposalService
from app.users.services import create_user
from app.users.models import User
from tests.test_proposals import _create_lead, _proposal_data, _setup_org
from tests.test_proposals import _login as _proposals_login


def _login(client, email):
    """Log in an admin who has 2FA set up (otherwise pages redirect to 2FA setup)."""
    user = User.query.filter_by(email=email).one()
    user.totp_enabled = True
    db.session.commit()
    _proposals_login(client, email)


def _flashes(response) -> list[str]:
    text = response.get_data(as_text=True)
    return [html.unescape(m).strip() for m in re.findall(r'<div class="flash [^"]*">(.*?)</div>', text, re.S)]


def _draft(app, ctx, lead_id):
    with app.app_context():
        proposal = ProposalService.create(lead_id, _proposal_data(), ctx["admin_id"], ctx["org_id"])
        db.session.commit()
        return proposal.id


# --- M1: proposal send ----------------------------------------------------------------


def test_proposal_send_says_when_no_email_left(app, client):
    app.config["EMAIL_SENDING_ENABLED"] = False
    ctx = _setup_org(app, "m1-off")
    lead_id = _create_lead(app, ctx["org_id"], ctx["stage_id"])
    proposal_id = _draft(app, ctx, lead_id)
    _login(client, ctx["admin_email"])

    response = client.post(f"/proposals/{proposal_id}/send", follow_redirects=True)

    messages = _flashes(response)
    assert len(messages) == 1
    assert "sähköpostia ei lähetetty" in messages[0]
    assert "/p/" in messages[0]
    assert "Tarjous lähetetty" not in messages[0]
    with app.app_context():
        proposal = db.session.get(Proposal, proposal_id)
        assert proposal.is_locked and proposal.view_token  # the link still works


@patch("app.proposals.services.EmailService.send_to_lead", return_value={"status": "sent"})
def test_proposal_send_names_the_address_when_emailed(_mock_send, app, client):
    ctx = _setup_org(app, "m1-on")
    lead_id = _create_lead(app, ctx["org_id"], ctx["stage_id"], email="iida@as-oy-testi.fi")
    proposal_id = _draft(app, ctx, lead_id)
    _login(client, ctx["admin_email"])

    response = client.post(f"/proposals/{proposal_id}/send", follow_redirects=True)

    assert _flashes(response)[0].startswith("Tarjous lähetetty osoitteeseen iida@as-oy-testi.fi.")


def test_send_with_delivery_reports_disabled_email(app):
    app.config["EMAIL_SENDING_ENABLED"] = False
    ctx = _setup_org(app, "m1-svc")
    lead_id = _create_lead(app, ctx["org_id"], ctx["stage_id"])
    proposal_id = _draft(app, ctx, lead_id)
    with app.app_context():
        result = ProposalService.send_with_delivery(proposal_id, ctx["admin_id"], ctx["org_id"])
        assert result.emailed is False
        assert "/p/" in result.public_url


# --- Finnish error texts ------------------------------------------------------------------


def test_lead_form_number_errors_are_finnish(app, client):
    ctx = _setup_org(app, "fi-form")
    lead_id = _create_lead(app, ctx["org_id"], ctx["stage_id"])
    _login(client, ctx["admin_email"])

    response = client.post(
        f"/leads/{lead_id}",
        data={"first_name": "Testi", "email": "lead@test.com", "deal_value": "-5"},
    )

    text = html.unescape(response.get_data(as_text=True))
    assert "Number must be" not in text
    assert "Vähintään 0." in text


def test_ui_json_errors_are_finnish_but_rest_api_stays_english(app, client):
    ctx = _setup_org(app, "fi-json")
    lead_id = _create_lead(app, ctx["org_id"], ctx["stage_id"])
    _login(client, ctx["admin_email"])

    response = client.post(f"/leads/{lead_id}/stage", json={})
    assert response.status_code == 400
    assert response.get_json()["error"]["message"] == "Valitse vaihe."

    api = client.get("/api/v1/leads", headers={"X-API-Key": "fl_live_wrong"})
    assert api.get_json()["error"]["message"] == "Invalid API key."


def test_foreign_stage_from_pipeline_is_finnish(app, client):
    ctx = _setup_org(app, "fi-stage")
    lead_id = _create_lead(app, ctx["org_id"], ctx["stage_id"])
    with app.app_context():
        foreign_stage = get_default_stage(ctx["other_org_id"]).id
    _login(client, ctx["admin_email"])

    response = client.post(f"/leads/{lead_id}/stage", json={"stage_id": foreign_stage})

    message = response.get_json()["error"]["message"]
    assert response.status_code == 400
    assert not re.search(r"[A-Za-z]+ (not found|is required)", message), message


def test_archive_form_without_permission_shows_a_message_not_json(app, client):
    ctx = _setup_org(app, "fi-archive")
    lead_id = _create_lead(app, ctx["org_id"], ctx["stage_id"])
    with app.app_context():
        create_user("myyja-fi-archive@test.com", "securepassword1", role="user", organization_id=ctx["org_id"])
        db.session.commit()
    client.post("/auth/login", data={"email": "myyja-fi-archive@test.com", "password": "securepassword1"})

    response = client.post(f"/leads/{lead_id}", data={"_method": "DELETE"}, follow_redirects=True)

    assert response.content_type.startswith("text/html")
    assert "Sinulla ei ole oikeutta arkistoida liidejä." in _flashes(response)


def test_team_invite_without_email_has_no_setting_names(app, client):
    app.config["EMAIL_SENDING_ENABLED"] = False
    ctx = _setup_org(app, "fi-invite")
    _login(client, ctx["admin_email"])

    response = client.post(
        "/settings/team/invite",
        data={"email": "uusi-fi-invite@test.com", "role": "user"},
        follow_redirects=True,
    )

    message = next(m for m in _flashes(response) if "ei voitu lähettää" in m)
    assert "ei voitu lähettää: sähköpostin lähetys ei ole käytössä." in message
    assert "EMAIL_SENDING_ENABLED" not in message
    assert ".)" not in message
