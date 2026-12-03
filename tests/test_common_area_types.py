"""Common areas got their own type (3.12.2026) and apartment work is also read
from the listing text, so a profile of "huoneistot + yleiset tilat + muut"
sees all of it (app/listings/text_types.py)."""

from datetime import datetime, timezone

import pytest

from app.extensions import db
from app.listings import services as svc
from app.listings.import_services import _renovation_type
from app.listings.models import Listing, ListingMatch, ListingRenovation
from app.listings.nl_search import RENOVATION_WORDS
from app.listings.pts import RENOVATION_MARKS
from app.listings.text_types import APARTMENTS, COMMON_AREAS, backfill_text_types, find_text_types
from app.search.constants import REMONTTITYYPIT
from app.search.profile_services import create_profile
from app.users.services import create_organization

NOW = datetime.now(timezone.utc)
OTHER = "Muu remontti"


def _listing(ext, renovations=(), status="done", **fields):
    listing = Listing(
        source="oikotie",
        external_id=str(ext),
        maakunta="Uusimaa",
        kaupunki="Espoo",
        osoite=f"Testitie {ext}",
        url=f"https://asunnot.oikotie.fi/myytavat-asunnot/espoo/{ext}",
        analysis_status=status,
        first_seen_at=NOW,
        last_seen_at=NOW,
        published_at=NOW,
        **fields,
    )
    for rtype, evidence in renovations:
        listing.renovations.append(ListingRenovation(remonttityyppi=rtype, confidence=90, evidence=evidence))
    db.session.add(listing)
    db.session.flush()
    return listing


def test_common_areas_type_is_offered_and_marked():
    assert COMMON_AREAS in REMONTTITYYPIT
    assert APARTMENTS in REMONTTITYYPIT
    assert set(RENOVATION_MARKS) == set(REMONTTITYYPIT)
    assert COMMON_AREAS in RENOVATION_WORDS
    assert _renovation_type("yleisten tilojen remontti") == COMMON_AREAS


@pytest.mark.parametrize(
    "text, expected, timing",
    [
        ("Tulevat remontit: 2027 porrashuoneiden maalaus ja lattioiden uusiminen.", {COMMON_AREAS}, "2027"),
        ("2028 saunaosaston remontti, 2029 hissien uusiminen.", {COMMON_AREAS}, "2028"),
        ("Pesutuvan ja kuivaushuoneen kunnostus suunnitteilla 2027.", {COMMON_AREAS}, "2027"),
        ("Väestönsuojan peruskorjaus 2026.", {COMMON_AREAS}, "2026"),
        ("Yleisten tilojen pintaremontti 2027.", {COMMON_AREAS}, "2027"),
        ("2026 huoneistojen keittiöiden uusiminen.", {APARTMENTS}, "2026"),
        ("Osakkaiden huoneistojen kylpyhuoneremontit 2027.", {APARTMENTS}, "2027"),
    ],
)
def test_common_areas_and_apartments_are_found_from_text(text, expected, timing):
    found = find_text_types(text)
    assert set(found) & {COMMON_AREAS, APARTMENTS} == expected
    for rtype in expected:
        assert found[rtype]["timing"] == timing


@pytest.mark.parametrize(
    "text",
    [
        "Linjasaneeraus 2027, saunaosaston ilmanvaihtotyö.",
        "2027 hissien uusiminen sekä uima-allashuoneen ilmanvaihdon parantaminen käynnissä.",
        "Porraskäytävien ikkunoiden uusiminen 2028.",
        "Porrashuoneiden lukituksen uusiminen 2027.",
        "Linjasaneerauksen yhteydessä huoneistojen kylpyhuoneet uusitaan 2028.",
        "2026 huoneistojen hanojen ja WC-istuinten vaihto",
        "2027 julkisivujen maalaus, 2028 vesikaton uusiminen.",
    ],
)
def test_other_work_is_not_mistaken_for_common_areas_or_apartments(text):
    assert not set(find_text_types(text)) & {COMMON_AREAS, APARTMENTS}


def test_profile_of_apartments_common_areas_and_other_gets_all_three(app):
    with app.app_context():
        org = create_organization("Sisätila Oy", "sisatila")
        db.session.flush()
        profile = create_profile(
            org.id,
            name="Huoneistot, yleiset tilat ja muut",
            remonttityyppi=APARTMENTS,
            remonttityypit=[APARTMENTS, COMMON_AREAS, OTHER],
            regions=["Uusimaa"],
            daily_lead_limit=0,
        )
        profile.needs_rematch = False
        listings = [_listing(i, status="pending") for i in range(1, 5)]
        db.session.commit()

        for listing, rtype in zip(listings, (APARTMENTS, COMMON_AREAS, OTHER, "Julkisivuremontti")):
            svc.save_analysis(
                listing.id,
                {"status": "done", "renovations": [{"remonttityyppi": rtype, "confidence": 85, "timing": "2027"}]},
            )

        matched = {m.listing_id for m in ListingMatch.query.filter_by(profile_id=profile.id)}
        assert matched == {listings[0].id, listings[1].id, listings[2].id}


def test_older_listings_get_common_areas_from_their_other_renovation(app):
    with app.app_context():
        old = _listing(1, [(OTHER, "2027 porrashuoneiden maalaus ja saunaosaston remontti.")])
        db.session.commit()
        assert backfill_text_types() == 1
        types = {r.remonttityyppi for r in old.renovations}
        assert types == {OTHER, COMMON_AREAS}
        assert backfill_text_types() == 0
