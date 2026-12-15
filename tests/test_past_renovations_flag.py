"""PAST_RENOVATIONS_EXCLUDED (app/config.py) is off in production by default:
matching a listing again must not delete a target the customer already sees
because its renovation is dated years back (3.12.2026 the first scheduler run
after the 18.11. release removed 140 targets that way)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.extensions import db
from app.listings import services as svc
from app.listings.models import Listing, ListingMatch, ListingRenovation
from app.search.models import SearchProfile
from app.users.services import create_organization

NOW = datetime(2026, 12, 3, tzinfo=timezone.utc)
PIPE = "Putkiremontti"


@pytest.fixture(autouse=True)
def _only_this_rule(app, monkeypatch):
    """The narrower rule (tests/test_finished_renovations.py) would exclude the same listing."""
    monkeypatch.setitem(app.config, "FINISHED_RENOVATIONS_EXCLUDED", False)


def _setup():
    org = create_organization("Vanhat vuodet Oy", "vanhat-vuodet")
    profile = SearchProfile(
        organization_id=org.id, name="Putket", remonttityyppi=PIPE, remonttityypit=[PIPE],
        regions=["Uusimaa"], min_confidence=50, is_active=True, source="oikotie",
    )
    db.session.add(profile)
    listing = Listing(
        source="import", external_id="old1", maakunta="Uusimaa", kaupunki="Espoo", osoite="Katu 1",
        taloyhtio="As Oy Vanha", analysis_status="done", is_active=True, first_seen_at=NOW, published_at=NOW,
    )
    listing.renovations.append(
        ListingRenovation(remonttityyppi=PIPE, confidence=80, timing="2019", timing_year=2019,
                          evidence="Linjasaneeraus 2019.")
    )
    db.session.add(listing)
    db.session.commit()
    match = ListingMatch(
        organization_id=org.id, profile_id=profile.id, listing_id=listing.id, status="pending",
        confidence=80, created_at=NOW, released_at=NOW,
    )
    db.session.add(match)
    db.session.commit()
    return listing, match.id


@pytest.mark.parametrize("strict, kept", [(False, True), (True, False)])
def test_rematching_keeps_a_visible_target_unless_the_rule_is_on(app, strict, kept):
    with app.app_context():
        app.config["PAST_RENOVATIONS_EXCLUDED"] = strict
        try:
            listing, match_id = _setup()
            svc.match_listing(listing, now=NOW)
            db.session.commit()
            assert (db.session.get(ListingMatch, match_id) is not None) is kept
        finally:
            app.config["PAST_RENOVATIONS_EXCLUDED"] = True


def test_the_production_default_is_off():
    from app.config import Config

    assert Config.PAST_RENOVATIONS_EXCLUDED is False


def test_restore_puts_the_removed_target_back_once_and_not_as_new(app, monkeypatch):
    from app.listings import restore
    from app.listings.target_services import count_new_targets

    with app.app_context():
        listing, match_id = _setup()
        org_id = db.session.get(ListingMatch, match_id).organization_id
        app.config["PAST_RENOVATIONS_EXCLUDED"] = True
        svc.match_listing(listing, now=NOW)  # what production did on 3.12.
        db.session.commit()
        assert db.session.get(ListingMatch, match_id) is None
        app.config["PAST_RENOVATIONS_EXCLUDED"] = False
        try:
            monkeypatch.setattr(restore, "EXPECTED_REMOVED", {org_id: 1})
            assert restore.restore_removed_targets(dry_run=True, now=NOW)["restored"] == {org_id: 1}
            assert ListingMatch.query.filter_by(organization_id=org_id).count() == 0
            assert restore.restore_removed_targets(now=NOW)["restored"] == {org_id: 1}
            back = ListingMatch.query.filter_by(organization_id=org_id).one()
            assert back.status == "pending" and back.listing_id == listing.id
            assert count_new_targets(org_id, NOW - timedelta(days=1)) == 0
            # once only
            assert restore.restore_removed_targets(now=NOW) == {"restored": {}, "skipped": {}}
            assert ListingMatch.query.filter_by(organization_id=org_id).count() == 1
        finally:
            app.config["PAST_RENOVATIONS_EXCLUDED"] = True


def test_restore_adds_nothing_when_more_qualify_than_were_removed(app, monkeypatch):
    from app.listings import restore

    with app.app_context():
        listing, match_id = _setup()
        org_id = db.session.get(ListingMatch, match_id).organization_id
        db.session.delete(db.session.get(ListingMatch, match_id))
        db.session.commit()
        app.config["PAST_RENOVATIONS_EXCLUDED"] = False
        try:
            monkeypatch.setattr(restore, "EXPECTED_REMOVED", {})
            assert restore.restore_removed_targets(now=NOW) == {"restored": {}, "skipped": {org_id: 1}}
            assert ListingMatch.query.filter_by(organization_id=org_id).count() == 0
        finally:
            app.config["PAST_RENOVATIONS_EXCLUDED"] = True
