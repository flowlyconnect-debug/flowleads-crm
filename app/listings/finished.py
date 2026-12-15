"""Renovations that are over: the text says the work is done, or the plan's
last year has passed. Neither is a target (FINISHED_RENOVATIONS_EXCLUDED).

Deliberately narrow. The 3.12.2026 rule (PAST_RENOVATIONS_EXCLUDED) read the
plan's *first* year, so a running plan "2024-2028" counted as old and customers
lost good targets. Here a renovation stays whenever its text leaves room for
doubt: a year still to come, a decision, work going on, a window such as
"viiden vuoden sisällä", or a year that belongs to other, finished work
("ikkunoiden uusiminen (parvekkeet tehty 2024)").

`clean_finished_targets` (scheduler, daily) removes the waiting targets that
have nothing else to offer. Leads and hidden targets are never touched.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

AUDIT_ACTION = "finished_targets_removed"
# a plan's last year is over from July 1 of the next year: plans slip, and
# otherwise every "2026" target would vanish on New Year's Day
GRACE_UNTIL_MONTH = 7

# "2026", "2025-2027", "2022-24"; not a sum ("noin 2000 €") or a date, which is
# a meeting's or a survey's ("15.4.2024")
YEARS_RE = re.compile(
    r"(?<![\d,])(?<!\d\.)(20\d{2})(?:\s*[-–]\s*(20\d{2}|\d{2})(?!\d))?(?!\d)(?!\s*(?:€|eur|e\b|m2|m²|kpl|litra))",
    re.IGNORECASE,
)
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\s*[|;\n]\s*")
CLAUSE_RE = re.compile(r"[,;()]|\bsekä\b")

_DONE = re.compile(
    r"\b(tehty|tehtiin|tehdyt|uusittu|uusittiin|uusitut|korjattu|korjattiin|saneerattu|saneerattiin|"
    r"toteutettu|toteutettiin|vaihdettu|vaihdettiin|asennettu|asennettiin|remontoitu|remontoitiin|"
    r"puhdistettu|puhdistettiin|nuohottu|nuohottiin|saadetty|saadettiin|tasapainotettu|suoritettu|"
    r"suoritettiin|lisaeristetty|kunnostettu|kunnostettiin|"
    r"(remontti|saneeraus|korjaus) (on )?(valmistui|valmistunut))\b"
)
# any of these and the text is not only about finished work
_NOT_ONLY_DONE = re.compile(
    r"\b(tulee|tulev|tulos|tulla|suunnit|tarve|tarpe|tarvit|uusinta|kunnossapit|k?pts|aikana|aikataul|"
    r"kaynnis|alka|aloit|jatk|kesken|valmistuu|paatet|paatt|paato|hyvaks|valtuut|lupa|harki|edess|seuraav|"
    r"viela|osittain|osin\b|osa\b|osaan|loput|loppu|vaihe|kuntotut|kuntoarv|kuntokart|selvit|selvity|"
    r"tarkast|kuvau|kuvat|kartoit|kilpailut|tarjou|urakk|urakoi|laina|hanke|esitet|ehdot|suosit|mahdol|"
    r"myohemmin|lahivuo|ennen\b)"
    r"|\w(taan|daan|minen|misen|mista|miseen|misia|misten)\b|%"
)
# "ikkunoiden uusiminen on tehty 2023": the noun belongs to the done verb
_DONE_NOUN = re.compile(r"\b[\w-]+(minen|uusinta) (on )?(jo )?(tehty|suoritettu|toteutettu|tehtiin|suoritettiin|toteutettiin)\b")
# still open, whatever year is mentioned
_WINDOW = re.compile(
    r"vuoden (sisa|kulue|kulut|aikana|kunnossapi|suunnitelm)|vuotis|lahivuo|lahiaiko|lahitulev|lahimman|seuraav|siirret"
    r"|siirty|lykat|myohas|paatos|ei vuotta|ei vuosiluk|ajankoht\w* (ei|auki)|ajankohtaa ei|ei aikataul|ei mainit|202x"
)
# the year of a survey, a plan or a meeting is its date, not when the work is done
_SURVEY = re.compile(r"selvity|kuntotut|kuntoarv|kartoit|tarkast|tutkimu|suunnitelm|suunnittelu|ohjelma|esitet|paivat|kokou")


def fold(value: str | None) -> str:
    """Lowercase without accents; punctuation stays."""
    text = unicodedata.normalize("NFKD", value or "")
    return "".join(ch for ch in text if not unicodedata.combining(ch)).lower()


def year_spans(text: str | None) -> list[tuple[int, int]]:
    """[(first, last), ...] for the years in the text, "2022-24" = (2022, 2024)."""
    spans = []
    for match in YEARS_RE.finditer(text or ""):
        first, last = int(match.group(1)), match.group(2)
        if last and len(last) == 2:
            last = f"{match.group(1)[:2]}{last}"
        spans.append((first, max(first, int(last)) if last else first))
    return spans


def done_clause(clause: str | None, *, year: int | None = None) -> bool:
    """The words tell only of finished work ("IV-kanavien puhdistus tehtiin 2014")."""
    text = _DONE_NOUN.sub(r"\4", fold(clause))
    if not _DONE.search(text) or _NOT_ONLY_DONE.search(text):
        return False
    year = year or datetime.now(timezone.utc).year
    return not any(last > year for _, last in year_spans(text))


def schedule_years(text: str | None) -> list[tuple[int, int]]:
    """The years of the text that are not those of other, finished work."""
    return [
        span
        for sentence in _SENTENCE.split(text or "")
        for clause in CLAUSE_RE.split(sentence)
        if not done_clause(clause)
        for span in year_spans(clause)
    ]


def says_done(evidence: str | None, *, now: datetime | None = None) -> bool:
    """Every sentence of the evidence is about finished work."""
    year = (now or datetime.now(timezone.utc)).year
    text = re.sub(r"\[hakutuloksen tiivistelma\]", " ", fold(evidence))
    # "(yht." and the like: too short to say anything
    sentences = [s for s in _SENTENCE.split(text) if len(re.findall(r"[a-z]{3,}", s)) >= 2]
    if not sentences:
        return False
    for sentence in sentences:
        if not done_clause(sentence, year=year):
            return False
        # "Yläpohjan lisäeristys 2026 (vesikatot uusittu 2025)": only one part is done
        if any(re.search(r"[a-z]{4,}", c) and not _DONE.search(c) for c in re.split(r"[,()]", sentence)):
            return False
    return True


def _own_year(renovation, year: int) -> bool:
    """Whether `year` in the evidence is when this renovation was to be done,
    not the date of a survey or the year of another job on the same list."""
    from app.listings.text_types import TEXT_TYPE_CONFIDENCE, clause_names_type

    evidence = getattr(renovation, "evidence", None) or ""
    if str(year) not in evidence:
        return True  # the source gave the year apart from the quote
    from_text = getattr(renovation, "confidence", None) == TEXT_TYPE_CONFIDENCE
    for sentence in _SENTENCE.split(evidence):
        for clause in CLAUSE_RE.split(sentence):
            if done_clause(clause):
                continue
            for first, last in year_spans(clause):
                if not first <= year <= last:
                    continue
                if first != last:
                    return True  # a plan's range covers everything on its list
                if _SURVEY.search(fold(clause)):
                    continue
                if not from_text or clause_names_type(clause, renovation.remonttityyppi):
                    return True
    return False


def plan_over(renovation, *, now: datetime | None = None) -> bool:
    """The last year of the plan has passed and nothing suggests it goes on."""
    from app.listings.stages import is_ongoing, renovation_stage

    now = now or datetime.now(timezone.utc)
    timing = getattr(renovation, "timing", None)
    if re.search(r"20\d{2}\s*[-–]\s*$", timing or ""):
        return False  # "2025-": from 2025 on
    spans = year_spans(timing)
    last = max((end for _, end in spans), default=getattr(renovation, "timing_year", None))
    if not last:
        return False
    last_open = now.year - (2 if now.month < GRACE_UNTIL_MONTH else 1)
    if last > last_open:
        return False
    evidence = getattr(renovation, "evidence", None)
    if any(end > last_open for _, end in year_spans(evidence)):
        return False
    if _WINDOW.search(fold(evidence)) or is_ongoing(renovation) or renovation_stage(renovation) == "decided":
        return False
    return _own_year(renovation, last)


def is_finished(renovation, *, now: datetime | None = None) -> bool:
    """Done already or its plan is over: no target, and not part of what is
    coming at the housing company."""
    from flask import current_app, has_app_context

    if has_app_context() and not current_app.config.get("FINISHED_RENOVATIONS_EXCLUDED", True):
        return False
    if getattr(renovation, "is_estimate", False):
        return False
    return says_done(getattr(renovation, "evidence", None), now=now) or plan_over(renovation, now=now)


def fix_text_types(*, now: datetime | None = None) -> dict:
    """Rows the text reading (app/listings/text_types.py) saved before it knew
    finished work: a type that is only done is removed, a year taken from other
    work or a sum is corrected. No commit."""
    from app.extensions import db
    from app.listings.models import Listing, ListingRenovation
    from app.listings.text_types import TEXT_TYPE_CONFIDENCE, _PATTERNS, clause_names_type, find_text_types

    removed, retimed, companies = 0, 0, set()
    rows = (
        db.session.query(ListingRenovation, Listing.housing_id)
        .join(Listing, Listing.id == ListingRenovation.listing_id)
        .filter(
            ListingRenovation.confidence == TEXT_TYPE_CONFIDENCE,
            ListingRenovation.remonttityyppi.in_(list(_PATTERNS)),
            ListingRenovation.evidence.isnot(None),
            Listing.is_estimate.is_(False),
            Listing.source != "lupapiste",
        )
        .all()
    )
    for row, housing_id in rows:
        found = find_text_types(row.evidence)
        # the reader no longer finds the type because the clause naming it is done work
        only_done = row.remonttityyppi not in found and any(
            done_clause(c) and clause_names_type(c, row.remonttityyppi) for c in CLAUSE_RE.split(row.evidence)
        )
        if only_done or says_done(row.evidence, now=now):
            db.session.delete(row)
            removed += 1
        else:
            years = re.findall(r"(?<!\d)20\d{2}(?!\d)", row.timing or "")
            if not years or years[0] not in (row.evidence or ""):
                continue
            if any(first <= int(years[0]) <= last for first, last in schedule_years(row.evidence)):
                continue
            timing = found.get(row.remonttityyppi, {}).get("timing") or None
            row.timing = timing
            row.timing_year = year_spans(timing)[0][0] if timing else None
            retimed += 1
        if housing_id:
            companies.add(housing_id)
    db.session.flush()
    return {"removed": removed, "retimed": retimed, "companies": companies}


def clean_finished_targets(*, dry_run: bool = False, now: datetime | None = None) -> dict:
    """Remove the waiting targets whose wanted renovations are all finished.
    The audit row keeps every removed [profile id, listing id]."""
    from flask import current_app
    from sqlalchemy.orm import selectinload

    from app.core.audit import log_audit
    from app.extensions import db
    from app.listings.forecast import compute_outlooks
    from app.listings.models import Listing, ListingMatch
    from app.listings.services import _profile_wants

    now = now or datetime.now(timezone.utc)
    result: dict = {"rows_removed": 0, "rows_retimed": 0, "targets": {}}
    if not current_app.config.get("FINISHED_RENOVATIONS_EXCLUDED", True):
        return result
    fixed = fix_text_types(now=now)
    db.session.expire_all()  # collections loaded earlier still hold the deleted rows
    result["rows_removed"], result["rows_retimed"] = fixed["removed"], fixed["retimed"]
    companies = set(fixed["companies"])

    waiting = db.session.query(ListingMatch.listing_id).filter(ListingMatch.status == "pending").distinct()
    pairs: dict[str, list[list[int]]] = {}
    last_id = 0
    while True:
        listings = (
            Listing.query.options(selectinload(Listing.renovations))
            .filter(Listing.id > last_id, Listing.id.in_(waiting), Listing.is_estimate.is_(False))
            .order_by(Listing.id)
            .limit(500)
            .all()
        )
        if not listings:
            break
        last_id = listings[-1].id
        touched = {}
        for listing in listings:
            if not listing.renovations or any(is_finished(r, now=now) for r in listing.renovations):
                touched[listing.id] = listing
        if not touched:
            continue
        for match in ListingMatch.query.filter(
            ListingMatch.status == "pending", ListingMatch.listing_id.in_(list(touched))
        ):
            listing = touched[match.listing_id]
            renovation = _profile_wants(match.profile, listing, now=now) if match.profile else None
            if renovation is not None:
                match.confidence = renovation.confidence
                continue
            pairs.setdefault(str(match.organization_id), []).append([match.profile_id, match.listing_id])
            if listing.housing_id:
                companies.add(listing.housing_id)
            db.session.delete(match)
        db.session.flush()
    result["targets"] = {org: len(items) for org, items in pairs.items()}
    if dry_run:
        db.session.rollback()
        return result
    if pairs or result["rows_removed"] or result["rows_retimed"]:
        log_audit(
            AUDIT_ACTION,
            target_type="listing_matches",
            metadata={**result, "removed": pairs},
        )
        logger.info("Finished renovations cleaned: %s", result)
    db.session.commit()
    if companies:
        compute_outlooks(company_ids=sorted(companies), now=now)
    return result
