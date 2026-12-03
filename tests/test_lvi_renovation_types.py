"""LVI renovation types (11/2026): profiles can pick them, the Analyzer's
results are stored and matched, the old heating name still works, and
analysed listings can be sent back to the Analyzer."""

from datetime import datetime, timezone

import pytest

from app.extensions import db
from app.listings import services as svc
from app.listings.import_services import _renovation_type
from app.listings.models import Listing, ListingMatch, ListingRenovation
from app.search.constants import REMONTTITYYPIT
from app.search.profile_services import create_profile
from app.users.services import create_organization

NOW = datetime(2026, 11, 19, 12, 0, tzinfo=timezone.utc)
LVI = (
    "Putkiremontti",
    "Vesikalusteiden uusiminen / korjaaminen",
    "Lämmitystaparemontti",
    "Lämmityslaiteasennus",
    "Lämpöjohtoverkoston vianetsintä / tasapainotus",
)


def _listing(ext, renovations=(), status="done"):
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
    )
    for rtype in renovations:
        listing.renovations.append(ListingRenovation(remonttityyppi=rtype, confidence=90))
    db.session.add(listing)
    db.session.flush()
    return listing


def test_lvi_types_are_offered():
    for name in LVI:
        assert name in REMONTTITYYPIT
    assert "Lämmitysjärjestelmän remontti" not in REMONTTITYYPIT


def test_profile_with_lvi_types_gets_matching_targets(app):
    with app.app_context():
        org = create_organization("LVI Oy", "lvi")
        db.session.flush()
        profile = create_profile(
            org.id,
            name="LVI",
            remonttityyppi=LVI[1],
            remonttityypit=[LVI[1], LVI[3], LVI[4]],
            regions=["Uusimaa"],
            daily_lead_limit=0,
        )
        profile.needs_rematch = False
        listing = _listing(1, status="pending")
        other = _listing(2, status="pending")
        db.session.commit()

        result = svc.save_analysis(
            listing.id,
            {
                "status": "done",
                "renovations": [
                    {"remonttityyppi": LVI[4], "confidence": 85, "timing": "2027", "evidence": "linjasäätö 2027"},
                    # an old Analyzer workflow may still send the old name
                    {"remonttityyppi": "Lämmitysjärjestelmän remontti", "confidence": 70},
                ],
            },
        )
        assert result["matches"] == 1
        assert {r.remonttityyppi for r in listing.renovations} == {LVI[4], LVI[2]}
        svc.save_analysis(other.id, {"status": "done", "renovations": [{"remonttityyppi": "Julkisivuremontti", "confidence": 90}]})

        matches = ListingMatch.query.filter_by(profile_id=profile.id).all()
        assert [m.listing_id for m in matches] == [listing.id]
        assert matches[0].status == "pending"


def test_import_accepts_new_and_renamed_type_names():
    assert _renovation_type("Lämmitysjärjestelmän remontti") == "Lämmitystaparemontti"
    assert _renovation_type("lämpöjohtoverkoston vianetsintä") == LVI[4]
    assert _renovation_type("Vesikalusteiden uusiminen") == LVI[1]
    assert _renovation_type("lammityslaiteasennus") == LVI[3]


def test_requeue_analysis(app):
    with app.app_context():
        pipe = _listing(1, ["Putkiremontti"])
        other = _listing(2, ["Julkisivuremontti"])
        empty = _listing(3)
        db.session.commit()

        assert svc.requeue_analysis(dry_run=True) == 1
        assert pipe.analysis_status == "done"

        assert svc.requeue_analysis(dry_run=False) == 1
        db.session.expire_all()
        assert (pipe.analysis_status, other.analysis_status, empty.analysis_status) == ("pending", "done", "done")

        assert svc.requeue_analysis(all_listings=True, dry_run=False) == 2
        with pytest.raises(svc.ListingServiceError):
            svc.requeue_analysis(types=["Ei tällaista"])


def test_reanalyze_cli(app):
    with app.app_context():
        _listing(1, ["Huoneistoremontit"])
        db.session.commit()
    runner = app.test_cli_runner()
    out = runner.invoke(args=["reanalyze-listings"]).output
    assert "Kuiva-ajo: 1 kohdetta" in out
    out = runner.invoke(args=["reanalyze-listings", "--yes"]).output
    assert "1 kohdetta palautettu" in out
