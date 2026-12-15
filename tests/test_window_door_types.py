"""Windows and doors got their own type (9.12.2026). They used to be inside
"Julkisivuremontti" (doors nowhere), so a window and door installer's profile
saw every facade and balcony job. Read from the listing text as well, so older
listings tagged "Julkisivuremontti" get the type too (app/listings/text_types.py)."""

from datetime import datetime, timezone

import pytest

from app.extensions import db
from app.listings import permit_feed as pf
from app.listings.import_services import _renovation_type
from app.listings.models import Listing, ListingMatch, ListingRenovation
from app.listings.nl_search import RENOVATION_WORDS, parse_query
from app.listings.pts import RENOVATION_MARKS
from app.listings.text_types import WINDOWS_DOORS, backfill_text_types, find_text_types
from app.search.constants import REMONTTITYYPIT
from app.search.profile_services import create_profile
from app.users.services import create_organization

NOW = datetime.now(timezone.utc)
FACADE = "Julkisivuremontti"


def test_type_is_offered_marked_and_importable():
    assert WINDOWS_DOORS in REMONTTITYYPIT
    assert set(RENOVATION_MARKS) == set(REMONTTITYYPIT)
    assert WINDOWS_DOORS in RENOVATION_WORDS
    assert _renovation_type("ikkuna- ja oviremontti") == WINDOWS_DOORS


@pytest.mark.parametrize(
    "text, timing",
    [
        ("Tulevat remontit: ikkunoiden uusiminen 2027.", "2027"),
        ("Julkisivu- ja ikkunaremontti suunnitteilla 2026-2027.", "2026-2027"),
        ("Yhtiö päätti 2026 ulko-ovien uusimisen ja ikkunoiden huoltomaalauksen.", "2026"),
        ("Parvekeovien ja ikkunoiden vaihto PTS 2029", "2029"),
        ("Porrashuoneiden ovet uusitaan 2028", "2028"),
        ("Porraskäytävien ikkunoiden uusiminen 2028.", "2028"),
    ],
)
def test_windows_and_doors_are_found_from_text(text, timing):
    found = find_text_types(text)
    assert WINDOWS_DOORS in found
    assert found[WINDOWS_DOORS]["timing"] == timing


@pytest.mark.parametrize(
    "text",
    [
        "Ikkunat on vaihdettu 2015.",
        "Lukkojen uusiminen ja ovien sarjoitus 2027",
        "Ulko-oven oviautomatiikan asennus 2026.",
        "Ikkunoiden pesu keväällä 2027.",
        "Porrashuoneiden maalaus 2027.",
        "2027 julkisivujen maalaus, 2028 vesikaton uusiminen.",
    ],
)
def test_other_work_is_not_windows_or_doors(text):
    assert WINDOWS_DOORS not in find_text_types(text)


def test_door_work_in_a_stairwell_is_not_a_common_area_job():
    found = find_text_types("Porrashuoneiden ovet uusitaan 2028")
    assert set(found) == {WINDOWS_DOORS}


def test_water_fixture_and_radiator_words_match():
    # these patterns once held backspace characters instead of \b and never matched
    assert "Vesikalusteiden uusiminen / korjaaminen" in find_text_types("2027 hanat vaihdetaan.")
    assert "Lämmityslaiteasennus" in find_text_types("2027 patterit uusitaan.")


@pytest.mark.parametrize("text", ["ikkunat Uudellamaalla", "ikkunaremontit", "ulko-ovet", "ovet ja ikkunat 2027"])
def test_search_text_means_the_new_type(text):
    options = {"renovations": [], "cities": [], "buildings": []}
    assert parse_query(text, options, now=NOW)["params"]["renovation"] == WINDOWS_DOORS


def test_search_for_facades_stays_facade():
    options = {"renovations": [], "cities": [], "buildings": []}
    assert parse_query("julkisivut ja parvekkeet", options, now=NOW)["params"]["renovation"] == FACADE


@pytest.mark.parametrize(
    "work, expected",
    [
        ("Julkisivukorjaus, ikkunoiden uusiminen", {FACADE, WINDOWS_DOORS}),
        ("Ikkunoiden uusiminen", {WINDOWS_DOORS}),
        ("Parvekeovien uusiminen", {WINDOWS_DOORS}),
        ("Parvekkeiden korjaus", {FACADE}),
    ],
)
def test_permit_keywords(work, expected):
    found = {rtype for pattern, rtype in pf._TYPE_RULES if pattern.search(work)}
    assert found == expected


def test_older_facade_listing_gets_the_type_and_matches_a_window_profile(app):
    with app.app_context():
        org = create_organization("Ikkuna Oy", "ikkuna")
        db.session.flush()
        profile = create_profile(
            org.id, name="Ikkunat", remonttityyppi=WINDOWS_DOORS, regions=["Uusimaa"], daily_lead_limit=0
        )
        profile.needs_rematch = False
        listing = Listing(
            source="oikotie",
            external_id="1",
            maakunta="Uusimaa",
            kaupunki="Askola",
            osoite="Testitie 1",
            url="https://asunnot.oikotie.fi/myytavat-asunnot/askola/1",
            analysis_status="done",
            first_seen_at=NOW,
            last_seen_at=NOW,
            published_at=NOW,
        )
        listing.renovations.append(
            ListingRenovation(remonttityyppi=FACADE, confidence=90, evidence="2027 ikkunoiden ja ulko-ovien uusiminen.")
        )
        db.session.add(listing)
        db.session.commit()

        assert backfill_text_types() == 1
        assert {r.remonttityyppi for r in listing.renovations} == {FACADE, WINDOWS_DOORS}
        assert ListingMatch.query.filter_by(profile_id=profile.id, listing_id=listing.id).count() == 1


def test_changing_the_profile_types_reclasses_kept_matches(app):
    """A listing with a vague ventilation need and a planned window renovation:
    matched for ventilation it is only a need (Tarve); after the profile is
    switched to windows the same kept match must leave Tarve at once, not only
    at the hourly refresh."""
    from app.listings.housing import NEED_TIER
    from app.listings.services import rematch_profile
    from app.search.profile_services import update_profile

    ventilation = "Ilmanvaihdon puhdistus ja säätö"
    with app.app_context():
        org = create_organization("Vaihtaja Oy", "vaihtaja")
        db.session.flush()
        profile = create_profile(org.id, name="P", remonttityyppi=ventilation, regions=["Uusimaa"], daily_lead_limit=0)
        listing = Listing(
            source="oikotie",
            external_id="77",
            maakunta="Uusimaa",
            kaupunki="Espoo",
            osoite="Testitie 77",
            url="https://asunnot.oikotie.fi/myytavat-asunnot/espoo/77",
            analysis_status="done",
            first_seen_at=NOW,
            last_seen_at=NOW,
            published_at=NOW,
        )
        listing.renovations.append(
            ListingRenovation(remonttityyppi=ventilation, confidence=90, stage="need", evidence="Ilmanvaihto edessä joskus.")
        )
        listing.renovations.append(
            ListingRenovation(
                remonttityyppi=WINDOWS_DOORS,
                confidence=90,
                stage="planned",
                timing="2027",
                timing_year=2027,
                evidence="PTS: ikkunoiden uusiminen 2027.",
            )
        )
        db.session.add(listing)
        db.session.commit()

        rematch_profile(profile)
        match = ListingMatch.query.filter_by(profile_id=profile.id, listing_id=listing.id).one()
        assert match.tier == NEED_TIER

        update_profile(
            profile, name="P", remonttityyppi=WINDOWS_DOORS, remonttityypit=[WINDOWS_DOORS], regions=["Uusimaa"], is_active=True
        )
        db.session.commit()
        assert rematch_profile(profile) == 0  # nothing new: the same match is kept
        db.session.refresh(match)
        assert match.tier != NEED_TIER
