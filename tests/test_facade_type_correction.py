"""Window and door jobs stored as "Julkisivuremontti" (customer feedback
22.12.2026: irrelevant targets) become the window and door type."""

import pytest

from app.extensions import db
from app.listings.import_services import import_listings
from app.listings.models import Listing, ListingMatch, ListingRenovation
from app.listings.text_types import FACADE, WINDOWS_DOORS, correct_facade_types, window_door_only
from app.search.profile_services import create_profile
from tests.test_targets import NOW, _org


@pytest.mark.parametrize(
    "text",
    [
        "Ulko-ovien uusiminen (suositeltu) 2027. Ikkunoiden uusiminen 2028.",
        "[Hakutuloksen tiivistelmä] Ikkunoiden vaihto 2029 (suunnitellut työt 2025-2029).",
        "Maalämpöön siirtyminen 2027, ikkunoiden uusiminen 2028",
        "Etu- ja takapihan ovien uusiminen",
        "Parvekeovien uusiminen 2027",
    ],
)
def test_only_windows_or_doors(text):
    assert window_door_only(text)


@pytest.mark.parametrize(
    "text",
    [
        "",
        None,
        "Julkisivujen kunnostus ja ikkunoiden uusiminen 2027",
        "2026-2027 Julkisvun elastisten saumojen tarkastus, ikkunat 2028",
        "Ikkunoiden huoltomaalaus 2027",
        "Parvekkeiden korjaus ja ovien uusiminen",
        "Päätyseinän korjaus, ikkunoiden uusiminen",
        "Ikkunapeltien uusinta 2028",
        "Katon uusiminen 2028",  # neither: left for a person to judge
        "Puuvuorauksen uusiminen, ovet 2027",
        "Ovipuhelinten uusiminen 2027",
        "Ikkunat on vaihdettu 2015",
    ],
)
def test_facade_or_unclear_text_keeps_the_type(text):
    assert not window_door_only(text)


def _profile(org, rtype):
    profile = create_profile(org.id, name=rtype, remonttityyppi=rtype, regions=["Uusimaa"], daily_lead_limit=0)
    profile.needs_rematch = False
    db.session.commit()
    return profile


def _stored(number, evidence, *types):
    listing = Listing(
        source="import", external_id=str(number), maakunta="Uusimaa", kaupunki="Espoo", osoite=f"Testitie {number}",
        analysis_status="done", first_seen_at=NOW, last_seen_at=NOW, published_at=NOW,
    )
    for rtype in types:
        listing.renovations.append(ListingRenovation(remonttityyppi=rtype, confidence=80, evidence=evidence))
    db.session.add(listing)
    db.session.commit()
    return listing


def _match(org, profile, listing, status="pending"):
    db.session.add(
        ListingMatch(organization_id=org.id, profile_id=profile.id, listing_id=listing.id, status=status, confidence=80, released_at=NOW)
    )
    db.session.commit()


def test_import_corrects_the_type(app):
    with app.app_context():
        result = import_listings(
            [{"osoite": "Testitie 1", "kaupunki": "Espoo", "maakunta": "Uusimaa", "remonttityyppi": FACADE,
              "description": "Ikkunoiden ja ulko-ovien uusiminen 2027."}]
        )
        assert result["analysed"] == 1
        assert {r.remonttityyppi for r in Listing.query.one().renovations} == {WINDOWS_DOORS}


def test_stored_types_are_corrected_and_rematched(app):
    with app.app_context():
        facade_org, _ = _org("facade")
        window_org, _ = _org("window")
        facade_profile, _window = _profile(facade_org, FACADE), _profile(window_org, WINDOWS_DOORS)
        both = _stored(1, "Ikkunoiden uusiminen 2028", FACADE, WINDOWS_DOORS)
        only = _stored(2, "Ulko-ovien uusiminen 2028", FACADE)
        real = _stored(3, "Julkisivun ja ikkunoiden kunnostus 2028", FACADE)
        lead = _stored(4, "Ikkunoiden uusiminen 2029", FACADE)
        for listing in (both, only, real):
            _match(facade_org, facade_profile, listing)
        _match(facade_org, facade_profile, lead, status="lead_created")

        assert correct_facade_types(dry_run=True)["listings"] == 3
        assert {r.remonttityyppi for r in only.renovations} == {FACADE}

        result = correct_facade_types()
        assert result["listings"] == 3 and result["targets_removed"] == 2
        assert {r.remonttityyppi for r in both.renovations} == {WINDOWS_DOORS}
        assert {r.remonttityyppi for r in only.renovations} == {WINDOWS_DOORS}
        assert {r.remonttityyppi for r in real.renovations} == {FACADE}
        kept = {(m.listing_id, m.status) for m in ListingMatch.query.filter_by(organization_id=facade_org.id)}
        assert kept == {(real.id, "pending"), (lead.id, "lead_created")}  # a lead is never touched
        assert ListingMatch.query.filter_by(organization_id=window_org.id, listing_id=only.id).count() == 1

        assert correct_facade_types()["listings"] == 0
