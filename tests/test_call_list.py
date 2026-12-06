"""Soittolista: transfers put new leads on today's call list, and a call's
result is recorded in one click."""

from datetime import datetime, timedelta, timezone

from app.extensions import db
from app.leads.models import Activity, Lead
from app.listings import target_services as targets
from app.tasks import call_list as calls
from app.tasks.models import Task
from tests.test_targets import _listing, _login, _match_ids, _org, _profile


def _transfer(org, user):
    result = targets.transfer_targets(org.id, _match_ids(org), assigned_to=user.id)
    db.session.commit()
    return result["lead_ids"]


def _open_tasks(lead_id):
    return Task.query.filter(Task.lead_id == lead_id, Task.status.in_(("pending", "in_progress"))).all()


def test_auto_task_becomes_the_call_and_leads_without_phone_are_skipped(app):
    with app.app_context():
        org, user = _org("calls-prepare", role="admin")
        _profile(org)
        _listing(1, taloyhtio="As Oy Puhelin", isannoitsija_puh="040 000 0101")
        _listing(2, taloyhtio="As Oy Ei Numeroa")
        lead_ids = _transfer(org, user)
        phone_lead = Lead.query.filter_by(organization_id=org.id, company="As Oy Puhelin").one()
        assert [t.type for t in _open_tasks(phone_lead.id)] == ["follow_up"]  # the automatic "Ota yhteyttä"

        result = calls.prepare_call_tasks(org.id, lead_ids, user_id=user.id)
        db.session.commit()
        assert result == {"added": 1, "no_phone": 1, "already": 0}
        tasks = _open_tasks(phone_lead.id)
        assert len(tasks) == 1 and tasks[0].type == "call" and tasks[0].title == "Soita: As Oy Puhelin"

        again = calls.prepare_call_tasks(org.id, lead_ids, user_id=user.id)
        assert again["already"] == 1 and again["added"] == 0
        assert len(_open_tasks(phone_lead.id)) == 1


def test_call_list_shows_due_calls_and_counts_later_ones(app):
    with app.app_context():
        org, user = _org("calls-list", role="admin")
        _profile(org)
        _listing(1, taloyhtio="As Oy Tänään", isannoitsija_puh="040 1")
        _listing(2, taloyhtio="As Oy Myöhemmin", isannoitsija_puh="040 2")
        lead_ids = _transfer(org, user)
        calls.prepare_call_tasks(org.id, lead_ids, user_id=user.id)
        later = Task.query.filter_by(organization_id=org.id, title="Soita: As Oy Myöhemmin").one()
        later.due_date = datetime.now(timezone.utc) + timedelta(days=3)
        db.session.commit()

        data = calls.call_list(org.id, user_id=user.id)
        assert [t.title for t in data["due"]] == ["Soita: As Oy Tänään"]
        assert data["upcoming"] == 1
        assert calls.count_due_calls(org.id, user.id) == 1
        row = calls.call_row(data["due"][0])
        assert row["phone"] == "040 1" and row["renovation"] == "Lukkoremontti / kulunvalvonta"
        assert row["late"] is False


def test_outcomes_move_the_call_on_and_log_it(app):
    with app.app_context():
        org, user = _org("calls-outcome", role="admin")
        _profile(org)
        _listing(1, taloyhtio="As Oy Soitto", isannoitsija_puh="040 1")
        lead_ids = _transfer(org, user)
        calls.prepare_call_tasks(org.id, lead_ids, user_id=user.id)
        db.session.commit()
        task = Task.query.filter_by(organization_id=org.id, type="call").one()
        lead_id = task.lead_id

        calls.record_call_outcome(task.id, org.id, user_id=user.id, outcome="no_answer")
        db.session.commit()
        assert task.status == "pending"
        assert calls.count_due_calls(org.id, user.id) == 0  # moved to tomorrow morning
        assert db.session.get(Lead, lead_id).last_contacted_at is None

        calls.record_call_outcome(task.id, org.id, user_id=user.id, outcome="offer", note="Kokous 3.12.")
        db.session.commit()
        assert task.status == "completed"
        follow_up = Task.query.filter_by(lead_id=lead_id, title="Tee tarjous").one()
        assert follow_up.status == "pending" and follow_up.priority == "high"
        assert db.session.get(Lead, lead_id).last_contacted_at is not None
        logged = [a.content for a in Activity.query.filter_by(lead_id=lead_id, type="call").order_by(Activity.id)]
        assert logged == ["Ei vastannut", "Pyysi tarjouksen: Kokous 3.12."]


def test_call_list_page_and_transfer_option(app, client):
    with app.app_context():
        org, user = _org("calls-page", role="admin")
        _profile(org)
        _listing(1, taloyhtio="As Oy Soittolista", isannoitsija_puh="040 000 0101", isannoitsija_henkilo="Laura Mäkinen")
        org_id, email = org.id, user.email
        ids = _match_ids(org)

    _login(client, email)
    assert "Soittolista on tyhjä" in client.get("/tasks/calls").get_data(as_text=True)
    assert 'name="call_list"' in client.get("/targets").get_data(as_text=True)

    response = client.post("/targets/transfer", data={"match_ids": ids, "call_list": "1"}, follow_redirects=True)
    assert "1 liidi lisätty soittolistalle" in response.get_data(as_text=True)

    page = client.get("/tasks/calls").get_data(as_text=True)
    assert "As Oy Soittolista" in page and 'href="tel:0400000101"' in page and "Laura Mäkinen" in page
    with app.app_context():
        task_id = Task.query.filter_by(organization_id=org_id, type="call").one().id

    done = client.post(f"/tasks/{task_id}/call-outcome", data={"outcome": "meeting"}, follow_redirects=True)
    html = done.get_data(as_text=True)
    assert "Tapaaminen sovittu. Puhelu kirjattiin liidille." in html
    assert "Soittolista on tyhjä" in html
    bad = client.post(f"/tasks/{task_id}/call-outcome", data={"outcome": "meeting"}, follow_redirects=True)
    assert "Tämä puhelu on jo kirjattu." in bad.get_data(as_text=True)


def test_user_cannot_record_another_users_call(app, client):
    from app.users.services import create_user

    with app.app_context():
        org, admin = _org("calls-own", role="admin")
        seller = create_user("seller-calls@test.com", "securepassword1", role="user", organization_id=org.id)
        seller.totp_enabled = True
        _profile(org)
        _listing(1, isannoitsija_puh="040 1")
        lead_ids = _transfer(org, admin)
        calls.prepare_call_tasks(org.id, lead_ids, user_id=admin.id)
        db.session.commit()
        task_id = Task.query.filter_by(organization_id=org.id, type="call").one().id

    _login(client, "seller-calls@test.com")
    response = client.post(f"/tasks/{task_id}/call-outcome", data={"outcome": "meeting"}, follow_redirects=True)
    assert "Voit kirjata vain omia puheluitasi." in response.get_data(as_text=True)
    with app.app_context():
        assert db.session.get(Task, task_id).status == "pending"


def test_a_sellers_transfer_puts_the_call_on_their_own_list(app, client):
    """The lead is routed to someone else when created (here the admin); the
    seller who moved it owns it, and so its call (found by the browser test)."""
    from datetime import datetime, timezone

    from app.core.permissions import TWO_FA_SESSION_KEY
    from app.extensions import db
    from app.listings import services as svc
    from app.listings.models import Listing, ListingMatch, ListingRenovation
    from app.search.models import SearchProfile
    from app.tasks.models import Task
    from app.users.services import create_organization, create_user

    now = datetime.now(timezone.utc)
    with app.app_context():
        org = create_organization("Soitto Oy", "soitto-oy")
        db.session.flush()
        create_user("admin@soitto-oy.fi", "securepassword1", role="admin", organization_id=org.id)
        seller = create_user("myyja@soitto-oy.fi", "securepassword1", role="user", organization_id=org.id)
        seller.totp_enabled = True
        db.session.add(SearchProfile(organization_id=org.id, name="P", remonttityyppi="Putkiremontti", regions=["Koko Suomi"],
                                     source="oikotie", is_active=True, min_confidence=50, needs_rematch=False))
        db.session.commit()
        listing = Listing(source="import", external_id="soitto-1", maakunta="Pirkanmaa", taloyhtio="As Oy Soitto",
                          analysis_status="done", first_seen_at=now, last_seen_at=now, isannoitsija="I",
                          isannoitsija_puh="040 1", isannoitsija_email="i@soitto.example")
        db.session.add(listing)
        db.session.flush()
        db.session.add(ListingRenovation(listing_id=listing.id, remonttityyppi="Putkiremontti", confidence=85,
                                         evidence="Yhtiökokous päätti putkiremontista.", timing_year=now.year + 1))
        db.session.flush()
        svc.match_listing(listing, now=now)
        db.session.commit()
        match_id, seller_id = ListingMatch.query.filter_by(organization_id=org.id).one().id, seller.id
    client.post("/auth/login", data={"email": "myyja@soitto-oy.fi", "password": "securepassword1"})
    with client.session_transaction() as session:
        session[TWO_FA_SESSION_KEY] = True
    client.post("/targets/transfer", data={"match_ids": str(match_id), "call_list": "1"})
    with app.app_context():
        calls = Task.query.filter_by(type="call").all()
        assert [t.assigned_to for t in calls] == [seller_id]
    assert "As Oy Soitto" in client.get("/tasks/calls").get_data(as_text=True)


def _one_call(slug, number=1, **listing):
    org, user = _org(slug, role="admin")
    _profile(org)
    _listing(number, taloyhtio=f"As Oy Lopputulos {number}", isannoitsija_puh="040 1", **listing)
    lead_ids = _transfer(org, user)
    calls.prepare_call_tasks(org.id, lead_ids, user_id=user.id)
    db.session.commit()
    return org, user, Task.query.filter_by(organization_id=org.id, type="call").one()


def test_offer_makes_a_draft_proposal_and_moves_a_new_lead_on(app):
    from app.leads.models import PipelineStage
    from app.proposals.models import Proposal

    with app.app_context():
        org, user, task = _one_call("calls-offer")
        lead = db.session.get(Lead, task.lead_id)
        first = PipelineStage.query.filter_by(organization_id=org.id).order_by(PipelineStage.order_index).first()
        assert lead.stage_id == first.id

        result = calls.record_call_outcome(task.id, org.id, user_id=user.id, outcome="offer")
        db.session.commit()
        proposal = Proposal.query.filter_by(organization_id=org.id, lead_id=lead.id).one()
        assert result["proposal"].id == proposal.id and proposal.status == "draft"
        assert db.session.get(Lead, lead.id).stage_id != first.id  # Uusi -> Kontaktoitu


def test_callback_moves_the_call_to_the_chosen_time(app):
    with app.app_context():
        org, user, task = _one_call("calls-callback")
        when = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(days=2)

        result = calls.record_call_outcome(task.id, org.id, user_id=user.id, outcome="callback", when=when)
        db.session.commit()
        assert task.status == "pending" and result["when"] == when
        due = task.due_date if task.due_date.tzinfo else task.due_date.replace(tzinfo=timezone.utc)
        assert due == when
        assert calls.count_due_calls(org.id, user.id) == 0

        import pytest
        from app.tasks.services import TaskServiceError

        with pytest.raises(TaskServiceError):
            calls.record_call_outcome(
                task.id, org.id, user_id=user.id, outcome="callback", when=datetime.now(timezone.utc) - timedelta(hours=2)
            )


def test_meeting_with_a_time_goes_to_the_calendar(app):
    from app.calendar.models import CalendarEvent

    with app.app_context():
        org, user, task = _one_call("calls-meeting")
        when = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(days=3)

        result = calls.record_call_outcome(task.id, org.id, user_id=user.id, outcome="meeting", when=when)
        db.session.commit()
        event = CalendarEvent.query.filter_by(organization_id=org.id, lead_id=task.lead_id).one()
        assert result["event"].id == event.id and task.status == "completed"
        assert "As Oy Lopputulos" in event.title


def test_not_interested_marks_the_lead_lost_only_with_a_reason(app, client):
    from app.leads.models import PipelineStage

    with app.app_context():
        org, user, task = _one_call("calls-lost")
        org_id, email, task_id, lead_id = org.id, user.email, task.id, task.lead_id
        stage_before = db.session.get(Lead, lead_id).stage_id

    _login(client, email)
    page = client.get("/tasks/calls").get_data(as_text=True)
    assert 'name="lost_reason"' in page and 'name="meeting_date"' in page and 'name="callback_time"' in page
    client.post(f"/tasks/{task_id}/call-outcome", data={"outcome": "not_interested", "lost_reason": "no_budget"})
    with app.app_context():
        lead = db.session.get(Lead, lead_id)
        stage = db.session.get(PipelineStage, lead.stage_id)
        assert lead.stage_id != stage_before and stage.name.lower() in ("hävitty", "lost", "closed lost")
        assert lead.lost_reason == "no_budget"

    with app.app_context():
        org, user, task = _one_call("calls-kept", number=2)
        result = calls.record_call_outcome(task.id, org.id, user_id=user.id, outcome="not_interested")
        db.session.commit()
        assert result["lost"] is False and task.status == "completed"


def test_offer_from_the_page_links_to_the_new_proposal(app, client):
    from app.proposals.models import Proposal

    with app.app_context():
        org, user, task = _one_call("calls-offer-page")
        org_id, email, task_id = org.id, user.email, task.id

    _login(client, email)
    html = client.post(f"/tasks/{task_id}/call-outcome", data={"outcome": "offer"}, follow_redirects=True).get_data(as_text=True)
    with app.app_context():
        proposal = Proposal.query.filter_by(organization_id=org_id).one()
        assert f"/proposals/{proposal.id}" in html and "Avaa tarjous" in html
