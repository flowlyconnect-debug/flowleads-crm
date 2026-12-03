"""PAST_RENOVATIONS_EXCLUDED (app/config.py) is off in production by default:
matching a listing again must not delete a target the customer already sees
because its renovation is dated years back (3.12.2026 the first scheduler run
after the 18.11. release removed 140 targets that way)."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.extensions import db
from app.listings import services as svc
from app.listings.models import Listing, ListingMatch, ListingRenovation
from app.search.models import SearchProfile
from app.users.services import create_organization

NOW = datetime(2026, 12, 3, tzinfo=timezone.utc)
PIPE = "Putkiremontti"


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
