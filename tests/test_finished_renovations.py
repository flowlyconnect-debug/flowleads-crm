"""Done renovations and plans whose last year has passed are no targets
(app/listings/finished.py); running plans and anything unclear stay."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.extensions import db
from app.listings import services as svc
from app.listings.finished import AUDIT_ACTION, clean_finished_targets, plan_over, says_done, year_spans
from app.listings.models import Listing, ListingMatch, ListingRenovation
from app.listings.text_types import find_text_types
from app.search.models import SearchProfile
from app.users.models import AuditLog
from app.users.services import create_organization

NOW = datetime(2026, 12, 15, tzinfo=timezone.utc)
VENT = "Ilmanvaihdon puhdistus ja säätö"
HEAT = "Lämmityslaiteasennus"
WINDOWS = "Ikkuna- ja oviremontti"


@pytest.fixture(autouse=True)
def _as_in_production(app, monkeypatch):
    """The older, wider rule is off in production (app/config.py)."""
    monkeypatch.setitem(app.config, "PAST_RENOVATIONS_EXCLUDED", False)


@pytest.mark.parametrize("text", [
    "IV-kanavien puhdistus tehtiin vuonna 2014.",
    "[Hakutuloksen tiivistelmä] Lämmönvaihdin on uusittu vuonna 2004.",
    "Lämmönjakokeskus ja termostaattiventtiilit uusittu 2005.",
    "Yläpohjan lisäeristys tehty 2015 (yht.",
    "Vesimittarit on jo asennettu.",
])
def test_done_work_is_done(text):
    assert says_done(text, now=NOW)


@pytest.mark.parametrize("text", [
    None,
    "Putkiremontti 2027.",
    "Yläpohjan lisäeristys 2026 (vesikatot uusittu 2025)",
    "Patteriverkoston tasapainotus, ulko-ovet, linjasaneeraus tehty",
    "Käyttövesiputket uusittu osittain, loppujen käyttövesiputkien uusiminen lähiaikoina.",
    "Putkiremontin kuntotutkimus on tehty 2024.",
    "Ikkunoita on jo uusittu noin 80 %.",
    "Hissi uusittu 2019. Putkiremontti tulossa.",
])
def test_work_still_to_come_is_not_done(text):
    assert not says_done(text, now=NOW)


def _r(evidence, timing, *, rtype=WINDOWS, confidence=75, stage="planned"):
    spans = year_spans(timing)
    return SimpleNamespace(evidence=evidence, timing=timing, timing_year=spans[0][0] if spans else None,
                           remonttityyppi=rtype, confidence=confidence, stage=stage)


@pytest.mark.parametrize("evidence, timing", [
    ("Kunnossapitosuunnitelma 2021-2025: ikkunoiden korjaus tai uusiminen", "2021-2025"),
    ("Ikkunapakkojen vaihto oli ajastettu vuodelle 2025.", "2025"),
    ("Tiedossa olevat korjaukset 2022-24: ikkunoiden korjauksia", "2022"),
])
def test_a_plan_whose_last_year_has_passed_is_over(evidence, timing):
    assert plan_over(_r(evidence, timing), now=NOW)


@pytest.mark.parametrize("evidence, timing", [
    # the plan is running: the 3.12.2026 rule read its first year
    ("KPTS 2024-2029: ikkunoiden ja parvekeovien tiivistäminen", "2024-2029"),
    ("Ikkunoiden uusiminen 2025-2026", "2025-2026"),
    ("Ikkunoiden uusiminen", "2025-"),
    # the year is a sum, other finished work, a survey's date or another job's
    ("Ikkunaremontti (kustannus noin 2000 €), 2026 LVI-putkistot", "2000"),
    ("Ulko-ovien uusiminen, LVIS-remontti (ikkunat uusittu 2001)", "2001"),
    ("Ikkunoiden ja parvekeovien uusiminen 1-5 vuoden kuluessa (parvekkeiden kunnostus tehty 2024)", "2024"),
    ("Ikkunoiden uusiminen, kunnossapitotarveselvitys 2024", "2024"),
    ("Viiden vuoden suunnitelma: ikkunoiden uusiminen, sokkelin korjaus 2025", "2025"),
    ("Yhtiökokous hyväksyi vuonna 2021 ikkunoiden uusimisen viiden vuoden sisällä", "2021"),
    ("Ikkunaremontti 2025 on käynnissä", "2025"),
    ("Ikkunoiden uusiminen", None),
])
def test_a_running_or_unclear_plan_is_not_over(evidence, timing):
    assert not plan_over(_r(evidence, timing), now=NOW)


def test_a_decided_renovation_is_not_over():
    assert not plan_over(_r("Ikkunaremontti 2025", "2025", stage="decided"), now=NOW)


def test_new_year_does_not_end_last_years_plans():
    plan = _r("Ikkunaremontti 2026", "2026")
    assert not plan_over(plan, now=datetime(2027, 1, 1, tzinfo=timezone.utc))
    assert not plan_over(plan, now=datetime(2027, 6, 30, tzinfo=timezone.utc))
    assert plan_over(plan, now=datetime(2027, 7, 1, tzinfo=timezone.utc))


def test_the_text_reader_skips_done_work_and_wrong_years():
    assert VENT not in find_text_types("IV-kanavien puhdistus tehtiin vuonna 2014.")
    assert HEAT not in find_text_types("Lämmönvaihdin uusittu 2007.")
    assert find_text_types("Ulko-ovien uusiminen (ikkunat uusittu 2001)")[WINDOWS]["timing"] == ""
    assert find_text_types("Ikkunaremontti noin 2000 €, 2026 putkistot")[WINDOWS]["timing"] == "2026"


def test_a_date_is_not_the_renovations_year():
    text = "Kunnossapitotarveselvitys 15.4.2024: ulko-ovien uusiminen 2027-2028"
    assert find_text_types(text)[WINDOWS]["timing"] == "2027-2028"
    assert year_spans("v.2025 ikkunat") == [(2025, 2025)]


def _catalogue():
    org = create_organization("Siivous Oy", "siivous")
    types = [VENT, HEAT, WINDOWS]
    profile = SearchProfile(
        organization_id=org.id, name="P", remonttityyppi=VENT, remonttityypit=types, regions=["Uusimaa"],
        min_confidence=50, is_active=True, source="oikotie",
    )
    db.session.add(profile)
    db.session.flush()
    rows = {
        "done": [(VENT, "IV-kanavien puhdistus tehtiin vuonna 2014.", "2014")],
        "lead": [(VENT, "IV-kanavien puhdistus tehtiin vuonna 2013.", "2013")],
        "over": [(WINDOWS, "Ikkunaremontti 2025", "2025")],
        "running": [(WINDOWS, "Ikkunoiden uusiminen 2024-2028", "2024-2028")],
        "wrong_year": [(WINDOWS, "Ulko-ovien uusiminen (ikkunat uusittu 2001)", "2001")],
        "both": [(HEAT, "Lämmönvaihdin uusittu 2007.", "2007"), (WINDOWS, "Ikkunaremontti 2027", "2027")],
    }
    ids = {}
    for key, renovations in rows.items():
        listing = Listing(
            source="import", external_id=key, maakunta="Uusimaa", kaupunki="Espoo", osoite=f"{key} 1",
            analysis_status="done", is_active=True, first_seen_at=NOW, published_at=NOW,
        )
        for rtype, evidence, timing in renovations:
            listing.renovations.append(ListingRenovation(
                remonttityyppi=rtype, confidence=75, evidence=evidence, timing=timing, timing_year=int(timing[:4])))
        db.session.add(listing)
        db.session.flush()
        db.session.add(ListingMatch(
            organization_id=org.id, profile_id=profile.id, listing_id=listing.id, confidence=75, created_at=NOW,
            released_at=NOW, status="lead_created" if key == "lead" else "pending",
        ))
        ids[key] = listing.id
    db.session.commit()
    return org.id, profile.id, ids


def _matched(ids):
    have = {m.listing_id for m in ListingMatch.query.all()}
    return {key for key, listing_id in ids.items() if listing_id in have}


def test_the_cleanup_removes_only_finished_waiting_targets(app):
    with app.app_context():
        org_id, profile_id, ids = _catalogue()
        assert clean_finished_targets(dry_run=True, now=NOW)["targets"] == {str(org_id): 2}
        assert _matched(ids) == set(ids)  # the dry run changes nothing

        result = clean_finished_targets(now=NOW)
        assert result["targets"] == {str(org_id): 2}
        assert _matched(ids) == {"lead", "running", "wrong_year", "both"}
        wrong = ListingRenovation.query.filter_by(listing_id=ids["wrong_year"]).one()
        assert wrong.timing is None and wrong.timing_year is None
        assert [r.remonttityyppi for r in ListingRenovation.query.filter_by(listing_id=ids["both"])] == [WINDOWS]
        audit = AuditLog.query.filter_by(action=AUDIT_ACTION).one()
        removed = {tuple(pair) for pair in audit.metadata_json["removed"][str(org_id)]}
        assert removed == {(profile_id, ids["done"]), (profile_id, ids["over"])}

        # nothing comes back when the listings or the profile are matched again
        for listing in Listing.query.all():
            svc.match_listing(listing, now=NOW)
        db.session.commit()
        assert _matched(ids) == {"lead", "running", "wrong_year", "both"}
        assert clean_finished_targets(now=NOW)["targets"] == {}


def test_the_switch_turns_it_off(app, monkeypatch):
    with app.app_context():
        _, _, ids = _catalogue()
        monkeypatch.setitem(app.config, "FINISHED_RENOVATIONS_EXCLUDED", False)
        assert clean_finished_targets(now=NOW)["targets"] == {}
        assert _matched(ids) == set(ids)
