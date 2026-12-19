"""Where the customer works (invite, admin form, Kohteet) and the digest that
lists callable targets first."""

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from app.admin.invite_services import create_invite
from app.core.permissions import TWO_FA_SESSION_KEY
from app.extensions import db
from app.listings import target_services as targets
from app.listings.models import ListingMatch
from app.listings.services import rematch_profiles
from app.search.models import SearchProfile
from app.search.profile_services import needs_service_area
from app.tasks.settings import get_organization_settings
from app.users.models import AuditLog, Organization, User
from app.users.services import create_user
from tests.test_targets import NOW, PASSWORD, PIPE, _listing, _login, _org, _profile

WHOLE = ("Koko Suomi",)


def _invite(slug):
    actor = create_user(f"sa-{slug}@test.com", PASSWORD, role="superadmin")
    db.session.commit()
    token = create_invite(
        actor=actor, organization_name=f"Org {slug}", admin_email=f"{slug}@test.com", remonttityypit=[PIPE]
    ).token
    db.session.commit()
    return token


def test_invite_without_a_region_is_refused_and_keeps_the_link(app, client):
    with app.app_context():
        token = _invite("noarea")
    form = {"password": "brandnewpassword1", "password_confirm": "brandnewpassword1"}
    page = client.post(f"/invite/{token}", data=form).get_data(as_text=True)
    assert "Valitse alue, jolla teette urakoita." in page
    with app.app_context():
        assert User.query.filter_by(email="noarea@test.com").count() == 0
    with patch("app.email.services.EmailService.send_onboarding_complete_email"):
        assert client.post(f"/invite/{token}", data={**form, "regions": ["Kainuu", "Lappi"]}).status_code == 302
    with app.app_context():
        profile = SearchProfile.query.one()
        assert profile.regions == ["Kainuu", "Lappi"]
        assert not needs_service_area(profile.organization_id)


def test_invite_keeps_the_ticked_regions_after_an_error(app, client):
    with app.app_context():
        token = _invite("keepticks")
    page = client.post(
        f"/invite/{token}", data={"password": "a", "password_confirm": "b", "regions": ["Kainuu"]}
    ).get_data(as_text=True)
    assert 'value="Kainuu" checked' in page


def test_admin_form_requires_a_region(app, client):
    with app.app_context():
        create_user("sa-form@test.com", PASSWORD, role="superadmin").totp_enabled = True
        db.session.commit()
    client.post("/auth/login", data={"email": "sa-form@test.com", "password": PASSWORD})
    with client.session_transaction() as sess:
        sess[TWO_FA_SESSION_KEY] = True
    data = {"organization_name": "Alueeton Oy", "admin_email": "a@alueeton.fi", "remonttityypit": [PIPE], "is_active": "y"}
    assert "Valitse alue" in client.post("/admin/customers/new", data=data).get_data(as_text=True)
    with app.app_context():
        assert Organization.query.filter_by(name="Alueeton Oy").count() == 0
    assert client.post("/admin/customers/new", data={**data, "region_mode": "all_finland"}).status_code == 302
    with app.app_context():
        assert SearchProfile.query.one().regions == ["Koko Suomi"]


def test_kohteet_asks_the_area_once_and_narrows_the_profile(app, client):
    with app.app_context():
        org, user = _org("askarea", role="admin")
        _profile(org, regions=WHOLE)
        narrowed = _profile(org, regions=("Lappi",), name="Oma", rtype=PIPE)
        _listing(1)
        _listing(2, maakunta="Kainuu", kaupunki="Kajaani")
        assert ListingMatch.query.filter_by(organization_id=org.id).count() == 2
        email, org_id, narrowed_id = user.email, org.id, narrowed.id
    _login(client, email)
    assert 'data-testid="service-area"' in client.get("/targets").get_data(as_text=True)

    # nothing chosen: asked again
    client.post("/targets/service-area", data={})
    assert 'data-testid="service-area"' in client.get("/targets").get_data(as_text=True)

    client.post("/targets/service-area", data={"regions": ["Kainuu"]})
    assert 'data-testid="service-area"' not in client.get("/targets").get_data(as_text=True)
    with app.app_context():
        rematch_profiles()
        matches = ListingMatch.query.filter_by(organization_id=org_id, status="pending").all()
        assert [m.listing.maakunta for m in matches] == ["Kainuu"]
        assert db.session.get(SearchProfile, narrowed_id).regions == ["Lappi"]  # already narrowed by hand
        assert AuditLog.query.filter_by(action="service_area_chosen", organization_id=org_id).count() == 1


def test_whole_country_is_a_choice_and_sellers_are_not_asked(app, client):
    with app.app_context():
        org, admin = _org("wholechoice", role="admin")
        seller = create_user("seller-whole@test.com", PASSWORD, role="user", organization_id=org.id)
        _profile(org, regions=WHOLE)
        db.session.commit()
        admin_email, seller_email, org_id = admin.email, seller.email, org.id
    seller_client = app.test_client()
    with app.app_context():
        _login(seller_client, seller_email)
        assert 'data-testid="service-area"' not in seller_client.get("/targets").get_data(as_text=True)
        assert seller_client.post("/targets/service-area", data={"regions": ["Lappi"]}).status_code == 403
    with app.app_context():
        _login(client, admin_email)
        client.post("/targets/service-area", data={"region_mode": "all_finland"})
        assert 'data-testid="service-area"' not in client.get("/targets").get_data(as_text=True)
    with app.app_context():
        assert SearchProfile.query.filter_by(organization_id=org_id).one().regions == ["Koko Suomi"]


def test_digest_lists_callable_targets_first_with_a_link_to_each(app, client, monkeypatch):
    sent = []
    monkeypatch.setattr("app.email.services.send_system_message", lambda message: sent.append(message))
    with app.app_context():
        org, user = _org("callfirst", role="admin")
        _profile(org)
        for index in range(1, 8):
            _listing(index, renovations=(("Lukkoremontti / kulunvalvonta", 95),))
        _listing(8, taloyhtio="As Oy Soitettava", renovations=(("Lukkoremontti / kulunvalvonta", 61),), hallitus_pj_puh="040 111 2222")
        rows = targets.new_target_rows(org.id, NOW - timedelta(days=1))
        assert rows[0]["title"] == "As Oy Soitettava" and [targets.row_has_phone(r) for r in rows] == [True] + [False] * 4
        assert targets.send_target_digests(now=NOW + timedelta(minutes=5)) == 1
        match_id, email = rows[0]["match"].id, user.email
    body = sent[0].body
    assert body.startswith("Puhelinnumero on tiedossa yhdessä kohteessa.")
    assert body.count("Puhelinnumero tiedossa") == 1 and body.count("Ei puhelinnumeroa") == 4
    assert f"/targets?target={match_id}\n" in body and "040 111 2222" not in body + sent[0].html
    assert "koko Suomesta" not in body  # this profile already has a region

    _login(client, email)
    page = client.get(f"/targets?target={match_id}").get_data(as_text=True)
    assert "As Oy Soitettava" in page and "As Oy Kohde 1" not in page and "Näytä kaikki kohteet" in page


def test_target_link_never_opens_another_customers_target(app, client):
    with app.app_context():
        org, _ = _org("linkowner")
        _profile(org)
        _, other = _org("linkother")
        _listing(1, taloyhtio="As Oy Vieras")
        match_id, email = ListingMatch.query.filter_by(organization_id=org.id).one().id, other.email
    _login(client, email)
    page = client.get(f"/targets?target={match_id}").get_data(as_text=True)
    assert "As Oy Vieras" not in page and "ei ole enää listalla" in page


def test_weekly_digest_goes_out_on_monday_morning_in_helsinki():
    sunday_night_utc = datetime(2026, 12, 20, 22, 30, tzinfo=timezone.utc)  # Monday 00.30 in Helsinki
    assert targets.digest_due("weekly", sunday_night_utc)
    assert not targets.digest_due("weekly", sunday_night_utc - timedelta(hours=2))
    assert targets.digest_due("daily", sunday_night_utc - timedelta(hours=2))


def test_weekly_digest_covers_the_whole_week(app, monkeypatch):
    monkeypatch.setattr("app.email.services.send_system_message", lambda message: None)
    with app.app_context():
        org, _ = _org("weekly", role="admin")
        _profile(org)
        _listing(1)
        get_organization_settings(org.id).targets_digest_frequency = "weekly"
        db.session.commit()
        monday = NOW + timedelta(days=(0 - NOW.weekday()) % 7 or 7)
        monday = monday.replace(hour=5, minute=30)
        assert targets.send_target_digests(now=monday + timedelta(days=1)) == 0
        ListingMatch.query.update({"released_at": monday - timedelta(days=5)})
        db.session.commit()
        assert targets.send_target_digests(now=monday) == 1
        assert targets.send_target_digests(now=monday + timedelta(days=7)) == 0


def test_digest_tells_a_whole_country_customer_to_choose_an_area(app, monkeypatch):
    sent = []
    monkeypatch.setattr("app.email.services.send_system_message", lambda message: sent.append(message))
    with app.app_context():
        org, _ = _org("digestarea", role="admin")
        _profile(org, regions=WHOLE)
        _listing(1)
        assert targets.send_target_digests(now=NOW + timedelta(minutes=5)) == 1
    assert "Valitse toiminta-alueenne" in sent[0].body and "Valitse toiminta-alueenne" in sent[0].html
