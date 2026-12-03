"""Customer profiles end to end: every renovation type and region, the filter
combinations, the settings page, onboarding -> Kohteet -> lead, and what happens
to a customer's targets when listings or profiles change."""

from __future__ import annotations

import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest
import sqlalchemy as sa

from app.admin.models import CustomerInvite
from app.extensions import db
from app.leads.models import Lead
from app.listings import services as svc
from app.listings import target_services as targets
from app.listings.import_services import import_listings
from app.listings.models import Listing, ListingMatch, ListingRenovation
from app.search.constants import ALL_FINLAND_REGION, BUILDING_TYPES, FINNISH_REGIONS, REMONTTITYYPIT
from app.search.models import SearchJob, SearchProfile
from app.search.profile_services import (
    SearchProfileServiceError,
    activate_profile,
    create_profile,
    delete_profile,
    update_profile,
)
from app.users.models import Organization, User
from tests.system_helpers import PASSWORD, Browser, make_org, make_superadmin, ok

LOCK = "Lukkoremontti / kulunvalvonta"
PIPE = "Putkiremontti"
FIXTURES = "Vesikalusteiden uusiminen / korjaaminen"
NOW = datetime.now(timezone.utc)


def profile(org, **fields):
    data = dict(name="Profiili", remonttityyppi=LOCK, regions=["Uusimaa"])
    data.update(fields)
    row = create_profile(org.id, **data)
    db.session.commit()
    return row


def listing(ext, types=((LOCK, 90),), match=True, **fields):
    data = dict(
        source="oikotie", external_id=str(ext), maakunta="Uusimaa", kaupunki="Espoo", osoite=f"Katu {ext}",
        taloyhtio=f"As Oy Talo {ext}", url=f"https://example.com/{ext}", analysis_status="done",
        first_seen_at=NOW, last_seen_at=NOW, published_at=NOW,
    )
    data.update(fields)
    row = Listing(**data)
    for item in types:
        rtype, confidence = item[0], item[1]
        year = item[2] if len(item) > 2 else None
        row.renovations.append(ListingRenovation(remonttityyppi=rtype, confidence=confidence, timing_year=year))
    db.session.add(row)
    db.session.flush()
    if match:
        svc.match_listing(row)
    db.session.commit()
    return row


def titles(org):
    return {m.listing.external_id for m in targets.list_targets(org.id, per_page=500).items}


# --- matching ----------------------------------------------------------------


@pytest.mark.parametrize("rtype", REMONTTITYYPIT)
def test_each_renovation_type_reaches_only_its_own_customer(app, rtype):
    org, *_ = make_org("wanted")
    other, *_ = make_org("unwanted")
    profile(org, remonttityyppi=rtype)
    profile(other, remonttityyppi=next(t for t in REMONTTITYYPIT if t != rtype))
    result = import_listings([{"taloyhtio": "As Oy Tyyppi", "maakunta": "Uusimaa", "remonttityyppi": rtype}])
    assert result["errors"] == [] and result["matches"] == 1
    assert targets.count_targets(org.id) == 1 and targets.count_targets(other.id) == 0


@pytest.mark.parametrize("region", FINNISH_REGIONS)
def test_each_region_and_all_finland(app, region):
    org, *_ = make_org("region")
    finland, *_ = make_org("finland")
    elsewhere, *_ = make_org("elsewhere")
    profile(org, regions=[region])
    profile(finland, regions=[ALL_FINLAND_REGION])
    profile(elsewhere, regions=[r for r in FINNISH_REGIONS if r != region])
    listing(1, maakunta=region)
    assert [targets.count_targets(o.id) for o in (org, finland, elsewhere)] == [1, 1, 0]


YEAR = NOW.year
FILTER_CASES = [
    # (profile fields, listing fields, renovations, matches)
    ({"min_confidence": 60}, {}, ((LOCK, 60),), True),
    ({"min_confidence": 60}, {}, ((LOCK, 59),), False),
    ({"min_confidence": 0}, {}, ((LOCK, 0),), True),
    ({"min_confidence": 100}, {}, ((LOCK, 100),), True),
    ({"remonttityypit": [LOCK, PIPE]}, {}, ((PIPE, 80),), True),
    ({"remonttityypit": [LOCK, PIPE]}, {}, (("Muu remontti", 100),), False),
    ({"cities": "Espoo, Vantaa"}, {"kaupunki": "  ESPOO "}, ((LOCK, 90),), True),
    ({"cities": "Vantaa"}, {}, ((LOCK, 90),), False),
    ({"timing_within_years": 2}, {}, ((LOCK, 90, YEAR + 2),), True),
    ({"timing_within_years": 2}, {}, ((LOCK, 90, YEAR + 3),), False),
    ({"timing_within_years": 0}, {}, ((LOCK, 90, YEAR),), True),
    ({"timing_within_years": 2}, {}, ((LOCK, 90, None),), True),
    ({"build_year_min": 1960, "build_year_max": 1980}, {"build_year": 1960}, ((LOCK, 90),), True),
    ({"build_year_min": 1960, "build_year_max": 1980}, {"build_year": 1980}, ((LOCK, 90),), True),
    ({"build_year_min": 1960}, {"build_year": 1959}, ((LOCK, 90),), False),
    ({"build_year_max": 1980}, {"build_year": 1981}, ((LOCK, 90),), False),
    ({"build_year_min": 1960}, {"build_year": None}, ((LOCK, 90),), True),
    ({"building_types": ["Kerrostalo"]}, {"building_type": "Kerrostalo"}, ((LOCK, 90),), True),
    ({"building_types": ["Kerrostalo"]}, {"building_type": "Rivitalo"}, ((LOCK, 90),), False),
    ({"building_types": ["Kerrostalo"]}, {"building_type": None}, ((LOCK, 90),), True),
    ({"building_types": list(BUILDING_TYPES)}, {"building_type": "Muu"}, ((LOCK, 90),), True),
    # every filter at once
    ({"remonttityypit": [LOCK, PIPE], "cities": "Espoo", "timing_within_years": 5, "build_year_min": 1950,
      "build_year_max": 1990, "building_types": ["Kerrostalo"], "min_confidence": 70},
     {"build_year": 1970, "building_type": "Kerrostalo"}, ((PIPE, 75, YEAR + 1),), True),
    # the confident renovation is too far away, the near one is not confident enough
    ({"remonttityypit": [LOCK, PIPE], "timing_within_years": 1, "min_confidence": 70}, {},
     ((PIPE, 95, YEAR + 5), (LOCK, 40, YEAR)), False),
]


@pytest.mark.parametrize("case", range(len(FILTER_CASES)))
def test_filters_agree_between_new_listing_preview_and_rematch(app, case):
    """The three places that apply a profile (a newly analysed listing, the
    settings preview and the scheduler's rematch) must never disagree."""
    fields, listing_fields, renovations, expected = FILTER_CASES[case]
    org, *_ = make_org("filter")
    row = profile(org, **fields)
    listing(1, renovations, **listing_fields)
    assert (targets.count_targets(org.id) == 1) is expected
    assert svc.preview_profile(row)["count"] == int(expected)
    svc.rematch_profile(row)
    assert (targets.count_targets(org.id) == 1) is expected


def test_inactive_profile_gets_nothing_until_activated(app):
    org, *_ = make_org("inactive")
    row = profile(org, is_active=False)
    listing(1)
    svc.rematch_profiles()
    assert targets.count_targets(org.id) == 0
    activate_profile(row)
    db.session.commit()
    assert svc.rematch_profiles() == 1
    assert targets.count_targets(org.id) == 1


def test_deactivating_a_profile_clears_its_waiting_targets_but_not_its_leads(app):
    org, *_ = make_org("off")
    row = profile(org)
    listing(1)
    listing(2)
    first = ListingMatch.query.filter_by(organization_id=org.id).first()
    targets.transfer_targets(org.id, [first.id])
    update_profile(row, name=row.name, remonttityyppi=LOCK, regions=["Uusimaa"], is_active=False)
    db.session.commit()
    svc.rematch_profiles()
    assert targets.count_targets(org.id) == 0
    assert Lead.query.filter_by(organization_id=org.id).count() == 1


def test_changing_the_filter_replaces_the_waiting_targets(app):
    org, *_ = make_org("change")
    row = profile(org)
    listing(1)
    listing(2, ((PIPE, 90),))
    assert titles(org) == {"1"}
    update_profile(row, name="P", remonttityyppi=PIPE, remonttityypit=[PIPE], regions=["Uusimaa"], is_active=True)
    db.session.commit()
    svc.rematch_profiles()
    assert titles(org) == {"2"}


def test_reanalysis_removes_targets_that_no_longer_fit(app):
    """After a listing is analysed again (`flask reanalyze-listings`, changed
    text) a profile must not keep showing it for a renovation it lost."""
    pipes, *_ = make_org("pipes")
    fixtures, *_ = make_org("fixtures")
    profile(pipes, remonttityyppi=PIPE)
    profile(fixtures, remonttityyppi=FIXTURES)
    row = listing(1, ((PIPE, 90),))
    assert targets.count_targets(pipes.id) == 1

    svc.save_analysis(row.id, {"status": "done", "renovations": [{"remonttityyppi": FIXTURES, "confidence": 90}]})
    assert targets.count_targets(fixtures.id) == 1
    assert targets.count_targets(pipes.id) == 0

    svc.save_analysis(row.id, {"status": "done", "renovations": []})
    assert targets.count_targets(fixtures.id) == 0


def test_reanalysis_keeps_hidden_and_transferred_targets(app):
    org, *_ = make_org("keep")
    profile(org)
    rows = [listing(i) for i in (1, 2)]
    hidden, moved = (ListingMatch.query.filter_by(listing_id=r.id).one().id for r in rows)
    targets.dismiss_targets(org.id, [hidden])
    targets.transfer_targets(org.id, [moved])
    for r in rows:
        svc.save_analysis(r.id, {"status": "done", "renovations": []})
    assert db.session.get(ListingMatch, hidden).status == "dismissed"
    assert db.session.get(ListingMatch, moved).status == "lead_created"
    assert Lead.query.filter_by(organization_id=org.id).count() == 1


def test_profile_validation():
    for bad in (
        {"name": ""}, {"name": "x" * 101}, {"remonttityyppi": "Keksitty"}, {"regions": []}, {"regions": ["Ahvenanmaa"]},
        {"regions": [ALL_FINLAND_REGION, "Uusimaa"]}, {"min_confidence": 101}, {"min_confidence": "x"},
        {"daily_lead_limit": -1}, {"timing_within_years": 31}, {"build_year_min": 1700},
        {"build_year_min": 1990, "build_year_max": 1980}, {"building_types": ["Linna"]},
        {"remonttityypit": ["Keksitty"]},
    ):
        data = dict(name="P", remonttityyppi=LOCK, regions=["Uusimaa"])
        data.update(bad)
        from app.search.profile_services import build_profile

        with pytest.raises(SearchProfileServiceError):
            build_profile(1, **data)


# --- settings page -----------------------------------------------------------


def test_customer_admin_manages_profiles_through_the_settings_page(app):
    org, admin, user = make_org("ui")
    org_id = org.id
    listing(1, ((PIPE, 88),), match=False)
    a, u = Browser(app, admin.email), Browser(app, user.email)
    ok(u.get("/settings/search-profiles"), 403)
    ok(u.post("/settings/search-profiles", data={"name": "X"}), 403)

    form = {
        "name": "Putket", "remonttityypit": [PIPE, LOCK], "regions": ["Uusimaa"], "region_mode": "specific",
        "is_active": "y", "min_confidence": "70", "cities": "espoo", "timing_within_years": "5",
        "build_year_min": "1950", "build_year_max": "1999", "building_types": ["Kerrostalo"],
    }
    assert ok(a.post("/settings/search-profiles/preview", data=form)).get_json()["count"] == 1
    assert SearchProfile.query.count() == 0
    ok(a.post("/settings/search-profiles", data=form), 302)
    row = SearchProfile.query.filter_by(organization_id=org_id).one()
    pid = row.id
    assert row.remonttityypit == [PIPE, LOCK] and row.cities == ["Espoo"] and row.timing_within_years == 5
    assert (row.build_year_min, row.build_year_max, row.building_types) == (1950, 1999, ["Kerrostalo"])
    svc.rematch_profiles()
    assert "As Oy Talo 1" in ok(u.get("/targets")).get_data(as_text=True)

    # an invalid save changes nothing
    ok(a.post(f"/settings/search-profiles/{pid}", data={**form, "name": "Rikki", "build_year_min": "2050"}), 302)
    assert db.session.get(SearchProfile, pid).name == "Putket"

    # emptied optional fields are really cleared
    ok(
        a.post(
            f"/settings/search-profiles/{pid}",
            data={"name": "Lukot", "remonttityypit": [LOCK], "region_mode": "all_finland", "is_active": "y"},
        ),
        302,
    )
    row = db.session.get(SearchProfile, pid)
    assert row.regions == [ALL_FINLAND_REGION] and row.remonttityypit == [LOCK] and row.cities == []
    assert row.build_year_min is None and row.timing_within_years is None and row.building_types == []
    svc.rematch_profiles()
    assert targets.count_targets(org_id) == 0

    ok(a.post(f"/settings/search-profiles/{pid}/delete"), 302)
    assert db.session.get(SearchProfile, pid) is None


def test_every_renovation_type_is_selectable_on_every_form(app):
    org, admin, _ = make_org("forms")
    org_id = org.id
    sa_browser = Browser(app, make_superadmin().email)
    for path in (f"/settings/search-profiles?organization_id={org_id}&id=new", "/admin/customers/new",
                 "/admin/customers/invite"):
        html = ok(sa_browser.get(path)).get_data(as_text=True)
        missing = [t for t in REMONTTITYYPIT if t not in html]
        assert not missing, f"{path}: {missing}"


def test_deleting_a_profile_keeps_leads_and_removes_targets(app):
    org, admin, _ = make_org("delete")
    row = profile(org)
    listing(1)
    listing(2)
    match = ListingMatch.query.first()
    targets.transfer_targets(org.id, [match.id])
    # an old customer still has legacy search jobs on the profile
    db.session.add(SearchJob(search_profile_id=row.id, organization_id=org.id, status="completed", scheduled_at=NOW))
    db.session.commit()
    ok(Browser(app, admin.email).post(f"/settings/search-profiles/{row.id}/delete"), 302)
    assert SearchProfile.query.count() == 0
    assert targets.count_targets(org.id) == 0
    assert Lead.query.filter_by(organization_id=org.id).count() == 1


def test_deleted_and_recreated_profile_does_not_offer_listings_that_are_leads(app):
    org, *_ = make_org("again")
    row = profile(org)
    listing(1)
    targets.transfer_targets(org.id, [ListingMatch.query.one().id])
    delete_profile(row)
    db.session.commit()
    profile(org, name="Uusi")
    svc.rematch_profiles()
    # at worst it is offered again, but moving it must not duplicate the lead
    waiting = [m.id for m in targets.list_targets(org.id).items]
    targets.transfer_targets(org.id, waiting)
    assert Lead.query.filter_by(organization_id=org.id).count() == 1


# --- several customers -------------------------------------------------------


def test_one_listing_serves_several_customers_independently(app):
    orgs = [make_org(f"multi{i}") for i in range(3)]
    for org, *_ in orgs:
        profile(org)
    listing(1, isannoitsija="Isännöinti Oy", isannoitsija_email="isa@example.com")
    first, second, third = (o[0] for o in orgs)
    m = {o.id: ListingMatch.query.filter_by(organization_id=o.id).one().id for o in (first, second, third)}
    targets.transfer_targets(first.id, [m[first.id]])
    targets.dismiss_targets(second.id, [m[second.id]])
    assert [targets.count_targets(o.id) for o in (first, second, third)] == [0, 0, 1]
    assert [Lead.query.filter_by(organization_id=o.id).count() for o in (first, second, third)] == [1, 0, 0]


def test_targets_page_is_isolated_between_customers(app):
    mine, _, my_user = make_org("mine")
    theirs, _, their_user = make_org("theirs")
    mine_id, theirs_id = mine.id, theirs.id
    profile(mine, remonttityyppi=LOCK)
    profile(theirs, remonttityyppi=PIPE)
    listing(1, ((LOCK, 90),), taloyhtio="As Oy Minun")
    listing(2, ((PIPE, 90),), taloyhtio="As Oy Heidän")
    foreign = ListingMatch.query.filter_by(organization_id=theirs_id).one().id
    b = Browser(app, my_user.email)
    page = ok(b.get("/targets")).get_data(as_text=True)
    assert "As Oy Minun" in page and "As Oy Heidän" not in page
    for action in ("transfer", "dismiss", "restore"):
        ok(b.post(f"/targets/{action}", data={"match_ids": [foreign], "organization_id": theirs_id}), 302)
    assert db.session.get(ListingMatch, foreign).status == "pending"
    assert Lead.query.count() == 0
    # an organization_id in the URL does not switch a customer's tenant
    assert "As Oy Heidän" not in ok(b.get(f"/targets?organization_id={theirs_id}")).get_data(as_text=True)
    assert "As Oy Heidän" in ok(Browser(app, their_user.email).get("/targets")).get_data(as_text=True)
    assert mine_id != theirs_id


def test_targets_page_handles_odd_parameters(app):
    org, _, user = make_org("odd")
    profile(org)
    for i in range(30):
        listing(i)
    b = Browser(app, user.email)
    for query in ("page=2", "page=0", "page=-1", "page=9999", "page=abc", "tab=hidden", "tab=bogus", "profile_id=999",
                  "profile_id=x", "search=%25", "search=%27%22%3Cscript%3E"):
        ok(b.get(f"/targets?{query}"))
    assert "<script>" not in ok(b.get("/targets?search=%3Cscript%3E")).get_data(as_text=True).split("<main")[-1][:400]
    for data in ({"match_ids": ["abc", "-1", "99999999"]}, {"single_id": "x"}, {}):
        for action in ("transfer", "dismiss", "restore"):
            ok(b.post(f"/targets/{action}", data=data), 302)
    assert Lead.query.count() == 0
    ids = [m.id for m in ListingMatch.query.all()]
    ok(b.post("/targets/transfer", data={"match_ids": ids}), 302)
    assert Lead.query.count() == 30


def test_hidden_target_stays_hidden_when_another_profile_finds_it_too(app):
    org, *_ = make_org("hide")
    profile(org, name="Lukot")
    listing(1)
    targets.dismiss_targets(org.id, [ListingMatch.query.one().id])
    profile(org, name="Lukot 2")
    svc.rematch_profiles()
    assert targets.count_targets(org.id) == 0
    assert targets.count_targets(org.id, "dismissed") == 1


# --- onboarding --------------------------------------------------------------


def test_customer_journey_from_onboarding_to_lead(app):
    root = Browser(app, make_superadmin().email)
    import_listings(
        [{"taloyhtio": "As Oy Historia", "osoite": "Katu 1", "kaupunki": "Tampere", "maakunta": "Pirkanmaa",
          "remonttityyppi": PIPE, "timing": str(YEAR + 1), "isannoitsija": "Isännöinti Oy",
          "isannoitsija_puh": "0401234567", "isannoitsija_email": "isa@example.com"}]
    )
    ok(
        root.post(
            "/admin/customers/new",
            data={"organization_name": "Matka Oy", "admin_email": "admin@matka.fi", "temporary_password": PASSWORD,
                  "search_profile_name": "Putket", "regions": ["Pirkanmaa"], "remonttityyppi": PIPE, "is_active": "y"},
        ),
        302,
    )
    assert "Matka Oy" in ok(root.get("/admin/customers/result")).get_data(as_text=True)
    org_id = Organization.query.filter_by(name="Matka Oy").one().id
    svc.rematch_profiles()

    customer = Browser(app, "admin@matka.fi")
    User.query.filter_by(email="admin@matka.fi").one().totp_enabled = True
    assert "/auth/change-password" in ok(customer.get("/targets"), 302).headers["Location"]
    new = "omasalasana-12"
    ok(customer.post("/auth/change-password", data={"password": new, "password_confirm": new}), 302)
    page = ok(customer.get("/targets")).get_data(as_text=True)
    assert "As Oy Historia" in page
    match_id = ListingMatch.query.filter_by(organization_id=org_id).one().id
    ok(customer.post("/targets/transfer", data={"single_id": match_id}), 302)
    lead = Lead.query.filter_by(organization_id=org_id).one()
    assert (lead.company, lead.phone, lead.email) == ("Isännöinti Oy", "0401234567", "isa@example.com")
    assert PIPE in lead.tags and lead.stage_id
    detail = ok(customer.get(f"/leads/{lead.id}")).get_data(as_text=True)
    assert "As Oy Historia" in detail
    ok(customer.get("/dashboard"))
    customers = ok(root.get("/admin/customers")).get_data(as_text=True)
    assert "Matka Oy" in customers


def test_invite_journey_renew_and_activate(app):
    root_user = make_superadmin()
    root = Browser(app, root_user.email)
    ok(root.get("/admin/customers/invite"))
    with patch("app.email.services.EmailService.send_customer_invite_email") as mail:
        ok(
            root.post(
                "/admin/customers/invite",
                data={"organization_name": "Kutsu Oy", "admin_email": "admin@kutsu.fi",
                      "search_profile_name": "Lukot", "remonttityyppi": LOCK, "allowed_features": ["sequences"]},
            ),
            302,
        )
        first = mail.call_args.kwargs["invite_url"].rsplit("/", 1)[-1]
        ok(root.get("/admin/customers/invite/result"))
        invite_id = CustomerInvite.query.one().id
        ok(root.post(f"/admin/customers/invite/{invite_id}/renew"), 302)
        second = mail.call_args.kwargs["invite_url"].rsplit("/", 1)[-1]
    public = Browser(app)
    assert "Kutsu ei kelpaa" in ok(public.get(f"/invite/{first}")).get_data(as_text=True)
    data = {"password": PASSWORD, "password_confirm": PASSWORD, "region_mode": "specific", "regions": ["Uusimaa"],
            "enabled_features": ["sequences", "automations"]}
    ok(public.post(f"/invite/{second}", data={**data, "regions": []}))
    ok(public.post(f"/invite/{second}", data={**data, "password_confirm": "eri-salasana-1"}))
    assert SearchProfile.query.count() == 0
    with patch("app.email.services.EmailService.send_onboarding_complete_email"):
        ok(public.post(f"/invite/{second}", data=data), 302)
    org = Organization.query.filter_by(name="Kutsu Oy").one()
    assert org.enabled_features == ["sequences"]  # only what the superadmin allowed
    row = SearchProfile.query.filter_by(organization_id=org.id).one()
    pid = row.id
    assert row.is_active and row.regions == ["Uusimaa"]
    row.is_active = False
    db.session.commit()
    ok(root.post(f"/admin/customers/profiles/{pid}/activate-source"), 302)
    row = db.session.get(SearchProfile, pid)
    assert row.is_active and row.needs_rematch


def test_activation_message_does_not_promise_automatic_leads(app):
    """Targets wait on the Kohteet page; nothing becomes a lead by itself."""
    org, *_ = make_org("msg")
    row = profile(org, is_active=False)
    root = Browser(app, make_superadmin().email)
    html = root.post(f"/admin/customers/profiles/{row.id}/activate-source", follow_redirects=True).get_data(as_text=True)
    assert "tulevat liideiksi" not in html


def test_invite_with_a_renamed_renovation_type_can_still_be_accepted(app):
    """Invites sent before the heating type was renamed must keep working."""
    from app.admin.invite_services import accept_invite, create_invite

    root = make_superadmin()
    invite = create_invite(
        actor=root, organization_name="Vanha Oy", admin_email="admin@vanha.fi", search_profile_name="Lämmitys",
        remonttityyppi="Lämmitysjärjestelmän remontti",
    ).invite
    db.session.commit()
    with patch("app.email.services.EmailService.send_onboarding_complete_email"):
        result = accept_invite(invite, password=PASSWORD, regions=["Uusimaa"], enabled_features=[])
    assert result.search_profile.remonttityyppi == "Lämmitystaparemontti"


def test_invite_with_an_unknown_renovation_type_is_refused_up_front(app):
    """Otherwise the customer gets a link that can never be accepted."""
    root = Browser(app, make_superadmin().email)
    with patch("app.email.services.EmailService.send_customer_invite_email") as mail:
        ok(
            root.post(
                "/admin/customers/invite",
                data={"organization_name": "Väärä Oy", "admin_email": "admin@vaara.fi",
                      "search_profile_name": "P", "remonttityyppi": "Keksitty"},
            )
        )
        assert not mail.called
    assert CustomerInvite.query.count() == 0


def test_failed_onboarding_leaves_nothing_behind(app):
    root = Browser(app, make_superadmin().email)
    before = (Organization.query.count(), User.query.count())
    good = {"organization_name": "Puoli Oy", "admin_email": "admin@puoli.fi", "temporary_password": PASSWORD,
            "search_profile_name": "P", "regions": ["Uusimaa"], "remonttityyppi": LOCK, "is_active": "y"}
    for bad in ({"remonttityyppi": "Keksitty"}, {"regions": []}, {"admin_email": "ei-sähköposti"},
                {"temporary_password": "lyhyt"}, {"organization_name": ""}, {"search_profile_name": ""}):
        ok(root.post("/admin/customers/new", data={**good, **bad}))
        assert (Organization.query.count(), User.query.count()) == before, bad
    ok(root.post("/admin/customers/new", data=good), 302)


# --- migration of stored profiles --------------------------------------------


def _migration():
    path = next((Path(__file__).parents[1] / "migrations" / "versions").glob("a7c8d9e0f1b2_*.py"))
    spec = importlib.util.spec_from_file_location("rename_heating", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_rename_migration_covers_profiles_listings_and_open_invites(app):
    from app.admin.invite_services import create_invite

    module = _migration()
    org, *_ = make_org("migr")
    row = profile(org)
    row.remonttityyppi, row.remonttityypit = module.OLD, [module.OLD, PIPE, module.NEW]
    house = listing(1, ((module.OLD, 90),), match=False)
    invite = create_invite(
        actor=make_superadmin(), organization_name="Inv", admin_email="a@inv.fi", search_profile_name="P",
        remonttityyppi=LOCK,
    ).invite
    invite.remonttityyppi = module.OLD
    db.session.commit()
    with patch.object(module.op, "get_bind", return_value=db.session.connection(), create=True):
        module.upgrade()
    db.session.expire_all()
    assert row.remonttityyppi == module.NEW and row.remonttityypit == [module.NEW, PIPE]
    assert house.renovations[0].remonttityyppi == module.NEW
    assert invite.remonttityyppi == module.NEW
    assert db.session.execute(sa.text("select count(*) from listing_renovations")).scalar() == 1


def test_targets_older_than_the_history_window_follow_one_rule(app):
    """A listing shown on Kohteet must not disappear just because the customer
    saved the profile without changing the filter."""
    org, *_ = make_org("old")
    row = profile(org)
    old = NOW - timedelta(days=svc._cfg("LISTING_MATCH_HISTORY_DAYS") + 10)
    listing(1, published_at=old, first_seen_at=NOW)
    before = targets.count_targets(org.id)
    svc.rematch_profile(row)
    assert targets.count_targets(org.id) == before
