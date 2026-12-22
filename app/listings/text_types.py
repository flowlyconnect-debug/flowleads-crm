"""Renovation types found from a listing's own "tulevat remontit" text.

The types below are jobs that the earlier types (and the import files made
before they existed) folded into another type or "Muu remontti", or mentioned
only inside another renovation's evidence. They are picked up from the text:
the listing's summary of coming renovations and the evidence of its other
renovations, both of which describe work that is still to come.

Runs when an analysis is saved (imports and the Analyzer) and, for listings
stored earlier, once per scheduler start in the `listing_matching` job
(`backfill_text_types`).
A type the listing already has is never added twice.
"""

from __future__ import annotations

import re
import unicodedata

from app.extensions import db
from app.listings.finished import YEARS_RE, done_clause
from app.listings.models import Listing, ListingRenovation

VENTILATION = "Ilmanvaihdon puhdistus ja säätö"
ATTIC_INSULATION = "Yläpohjan lisäeristys"
# LVI types added 19.11.2026; earlier analyses put them in Putkiremontti,
# Lämmitysjärjestelmän remontti (now Lämmitystaparemontti), Huoneistoremontit or Muu.
WATER_FIXTURES = "Vesikalusteiden uusiminen / korjaaminen"
HEATING_METHOD = "Lämmitystaparemontti"
HEATING_DEVICES = "Lämmityslaiteasennus"
HEATING_NETWORK = "Lämpöjohtoverkoston vianetsintä / tasapainotus"
# 3.12.2026: common areas got their own type (earlier "Muu remontti"), and
# apartment work is also read from the text so a profile of "huoneistot +
# yleiset tilat + muut" sees all of it
COMMON_AREAS = "Yleisten tilojen remontti"
APARTMENTS = "Huoneistoremontit"
# 9.12.2026: windows and doors got their own type (earlier inside
# "Julkisivuremontti", doors nowhere); a listing keeps its facade type too
WINDOWS_DOORS = "Ikkuna- ja oviremontti"
TEXT_TYPE_CONFIDENCE = 75

# type -> alternatives; a type is found when every pattern of one alternative
# is in the same clause of the folded text
_PATTERNS: dict[str, tuple[tuple[re.Pattern, ...], ...]] = {
    VENTILATION: (
        # cleaning, measuring, adjusting
        (
            re.compile(r"ilmanvaih|\biv[- ]|ilmamaar|poistoilma"),
            re.compile(r"puhdist|nuoho|mittau|saato|saado|tasapainot"),
        ),
        # renewing the ventilation units or system ("ilmanvaihtokoneiden
        # peruskorjaus tai uusiminen"): the verb must follow the ventilation word
        (re.compile(r"(ilmanvaih\w*|\biv-\w+)\s+(uusi|uusinta|peruskorja|saneera)"),),
    ),
    ATTIC_INSULATION: (
        (
            re.compile(r"ylapohj|ullako|ullakk|vinti"),
            re.compile(r"erist"),
        ),
    ),
    WATER_FIXTURES: (
        (re.compile(r"vesikalust"),),
        (
            re.compile(r"\bhano|\bhanat\b|sekoittaj|wc-istu|vesimittar|sulkuventtiil|suihkukalust"),
            re.compile(r"uusi|uusinta|vaihd|vaihto|korja|asenn"),
        ),
    ),
    HEATING_METHOD: (
        (re.compile(r"maalamp|lampokaiv|lammitystav|lammitysmuod|hybridilammit|ilma-vesilampopump|poistoilmalampopump"),),
        (re.compile(r"kaukolampo|lampopump"), re.compile(r"siirty|vaihto|vaihdet|liity|liittym|hanke|selvit")),
    ),
    HEATING_DEVICES: (
        (
            re.compile(
                r"lammonjakokesk|lammonsiirr|lammonvaihdin|lammonjakohuone|lammityskattil|lammityslait"
                r"|kiertovesipump|termostaat|patteriventtiil|\bpatterie|\bpatterit\b"
            ),
            re.compile(r"uusi|uusinta|vaihd|vaihto|asenn|saneera|peruskorja"),
        ),
    ),
    HEATING_NETWORK: (
        (
            re.compile(r"perussaa|linjasaa|tasapainot|saato|saado|vianets"),
            re.compile(r"lammit|patteri|lampojohto|lammitysverk|lammitysputk"),
        ),
        (
            re.compile(r"lampojohto|lammitysverkost|patteriverkost|lammitysputk"),
            re.compile(r"vuot|vianets|korja|uusi|saneera"),
        ),
    ),
}
_WORK = r"remont|uusi|uusinta|kunnost|maalau|maalat|peruskorja|saneera|korjau|korjaami|korjat|pinnoit|laatoit|modernis"
_COMMON_PLACES = (
    r"yleiset tilat|yleisten tilojen|yleistil|yhteiset tilat|yhteisten tilojen|yhteistil"
    r"|porrashuone|porraskaytav|rappukaytav|porrask|saunaosast|talosauna|yhteissauna|taloyhtion sauna"
    r"|pesutup|pyykkitup|kuivaushuone|kuivatushuone|kerhohuone|vaestonsuoj|kellaritil|kellarikaytav"
    r"|ulkoiluvalinevarast|irtaimistovarast|uima-allas"
)
_PATTERNS[COMMON_AREAS] = ((re.compile(_COMMON_PLACES), re.compile(_WORK)),)
_DOORS = (
    r"ulko-?ov|parvekeov|huoneisto-?ov|porrashuoneen ov|porraskaytavan ov|rappukaytavan ov|sisaankaynnin ov"
    r"|kellarin ov|oviremont|\bovien\b|\bovet\b|\bovia\b"
)
_PATTERNS[WINDOWS_DOORS] = (
    (re.compile(r"ikkunaremont|ikkunasaneera|ikkunoiden uusi|ikkunoiden vaihto|ikkunat uusi"),),
    (re.compile(r"ikkun"), re.compile(_WORK + r"|vaihd|vaihto|huolto|tiivist|asenn")),
    (re.compile(_DOORS), re.compile(_WORK + r"|vaihd|vaihto|asenn")),
)
_PATTERNS[APARTMENTS] = (
    (re.compile(r"huoneistoremont|kylpyhuoneremont|keittioremont|pintaremont"),),
    (
        re.compile(r"huoneisto|asuntoje|asunnoissa|asuntojen"),
        re.compile(r"kylpyhuone|keittio|markatil|pesuhuone|lattiapin|seinapin|pintoje|kaapisto"),
        re.compile(_WORK),
    ),
)
# a clause that names one of these is another type's work ("linjasaneerauksen
# yhteydessä kylpyhuoneet uusitaan", "uima-allashuoneen ilmanvaihdon parannus")
_EXCLUDE: dict[str, re.Pattern] = {
    COMMON_AREAS: re.compile(r"ilmanvaih|\biv-|lukitu|lukko|lukkoj|kulunvalv|ovipuhel|ikkun|parvek|\bov(i|et|ien|ia|en)\b|oviremont"),
    # done work ("ikkunat on vaihdettu 2015") and locks, door phones, automation
    WINDOWS_DOORS: re.compile(
        r"vaihdettu|vaihdettiin|uusittu|uusittiin|korjattu|korjattiin|tehty|tehtiin|valmistu|asennettu"
        r"|lukitu|lukko|lukkoj|kulunvalv|ovipuhel|oviautom|ikkunanpes|ikkunoiden pes"
    ),
    APARTMENTS: re.compile(r"putk|linjasaneer|viemar|vesikalust|hano|hanat|sekoittaj|" + _COMMON_PLACES),
}
# 22.12.2026: import files and older analyses put window and door jobs under
# "Julkisivuremontti". A facade row whose own evidence names windows or doors
# and no work on the walls, balconies or surfaces is not a facade job. Wide on
# purpose: any of these words, or no window or door word at all, keeps the row.
FACADE = "Julkisivuremontti"
_FACADE_WORDS = re.compile(
    r"julkisi|julkisv|jukisi|facade|exterior|rappau|rapatt|rappaa|parveke(?!\w*-?ov)|parvekk(?!\w*-?ov)|terass|kuisti|luhti|luhtie"
    r"|seina|paaty|paady|sokkel|perusmuur|elementt|elasti|sauma|saumo|maala(?!mp)|maalip|vaipa|vaipp|ulkover|ulkovuor|ulkopuol|ulkopin"
    r"|verho|vuorau|vuorilau|laudoi|lauta|laato|laatt|puuosa|puuosi|puurak|tiili|betoni|erist|kylmasil|ikkunapel|mineriit"
)
_WINDOW_DOOR_WORDS = re.compile(r"ikkun|\b(\w*[a-z]-?)?ov(i|et|ien|ia|en)\b|oviremont")
_LOCK_WORDS = re.compile(r"ovipuhel|oviautom|ikkunanpes|ikkunoiden pes")


def window_door_only(evidence: str | None) -> bool:
    """The evidence of a facade row tells of window or door work and of no facade work."""
    folded = _fold(evidence)
    if not folded or _FACADE_WORDS.search(folded):
        return False
    return any(
        _WINDOW_DOOR_WORDS.search(_fold(clause)) and not _LOCK_WORDS.search(_fold(clause)) and not done_clause(clause)
        for clause in _CLAUSE_RE.split(evidence or "")
    )


def correct_facade_type(listing: Listing) -> bool:
    """Turn such a facade row into "Ikkuna- ja oviremontti", or drop it when
    the listing has that type already. Permits and register estimates have
    their own rules. No commit."""
    if listing.source == "lupapiste" or listing.is_estimate:
        return False
    row = next((r for r in listing.renovations if r.remonttityyppi == FACADE), None)
    if row is None or not window_door_only(row.evidence):
        return False
    if any(r.remonttityyppi == WINDOWS_DOORS for r in listing.renovations):
        listing.renovations.remove(row)
    else:
        row.remonttityyppi = WINDOWS_DOORS
    return True


FACADE_AUDIT_ACTION = "facade_types_corrected"


def correct_facade_types(*, dry_run: bool = False) -> dict:
    """Listings stored earlier: correct the type and rematch. A waiting target
    a profile no longer wants is removed (match_listing); leads and hidden
    targets are never touched. The audit row keeps the listing ids."""
    from app.core.audit import log_audit
    from app.listings.forecast import compute_outlooks
    from app.listings.models import ListingMatch
    from app.listings.services import match_listing

    rows = (
        db.session.query(Listing.id, ListingRenovation.evidence)
        .join(ListingRenovation, ListingRenovation.listing_id == Listing.id)
        .filter(
            ListingRenovation.remonttityyppi == FACADE,
            ListingRenovation.evidence.isnot(None),
            Listing.is_estimate.is_(False),
            Listing.source != "lupapiste",
        )
        .all()
    )
    ids = sorted(listing_id for listing_id, evidence in rows if window_door_only(evidence))
    result = {"listings": len(ids), "targets_removed": 0, "targets_added": 0}
    if dry_run or not ids:
        return result

    companies = set()
    for start in range(0, len(ids), 200):
        batch = ids[start : start + 200]
        waiting = ListingMatch.query.filter(ListingMatch.listing_id.in_(batch), ListingMatch.status == "pending")
        before, added = waiting.count(), 0
        for listing in Listing.query.filter(Listing.id.in_(batch)).all():
            if not correct_facade_type(listing):
                continue
            db.session.flush()
            added += len(match_listing(listing))
            if listing.housing_id:
                companies.add(listing.housing_id)
        result["targets_added"] += added
        result["targets_removed"] += before + added - waiting.count()
        log_audit(FACADE_AUDIT_ACTION, target_type="listings", metadata={"listing_ids": batch})
        # the type and its targets together: an interrupted run leaves nothing half done
        db.session.commit()
    if companies:
        compute_outlooks(company_ids=sorted(companies))
    return result


# SQL prefilter for the backfill (ILIKE, so accents as written)
_SQL_HINTS: dict[str, tuple[str, ...]] = {
    VENTILATION: ("%ilmanvaih%", "%IV-%", "%ilmamäär%", "%poistoilma%"),
    ATTIC_INSULATION: ("%yläpohj%", "%ullak%", "%vint%"),
    WATER_FIXTURES: ("%vesikalust%", "%hano%", "%hanat%", "%sekoittaj%", "%wc-istu%", "%vesimittar%", "%sulkuventtiil%"),
    HEATING_METHOD: ("%maalämp%", "%lämpökaiv%", "%lämmitystap%", "%lämmitysmuod%", "%lämpöpump%", "%kaukolämpö%"),
    HEATING_DEVICES: ("%lämmönjako%", "%lämmönsiirr%", "%lämmönvaihdin%", "%lämmityskattil%", "%lämmityslait%", "%kiertovesipump%", "%termostaat%", "%patteri%"),
    HEATING_NETWORK: ("%perussää%", "%linjasää%", "%tasapainot%", "%lämpöjohto%", "%lämmitysverk%", "%lämmitysputk%", "%vianets%"),
    COMMON_AREAS: (
        "%yleiset tilat%", "%yleisten tilojen%", "%yleistil%", "%yhteiset tilat%", "%yhteisten tilojen%", "%yhteistil%",
        "%porrashuo%", "%porrask%", "%rappuk%", "%sauna%", "%pesutup%", "%pyykkitup%", "%kuivaushuo%",
        "%kuivatushuo%", "%kerhohuo%", "%väestönsuoj%", "%kellari%", "%varast%", "%uima-allas%",
    ),
    WINDOWS_DOORS: ("%ikkun%", "%ulko-ov%", "%ulkoov%", "%parvekeov%", "%oviremont%", "% ovien %", "% ovet %", "% ovia %"),
    APARTMENTS: ("%huoneisto%", "%asunto%", "%asunnoissa%", "%kylpyhuoneremont%", "%keittiöremont%", "%pintaremont%"),
}
_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+|\s*[|\n]\s*")
_CLAUSE_RE = re.compile(r"[,;()]|\bsekä\b")


def _fold(value: str) -> str:
    text = unicodedata.normalize("NFKD", value or "")
    return "".join(ch for ch in text if not unicodedata.combining(ch)).lower()


def _timing(text: str) -> str:
    """The first year that is not that of other, finished work ("ikkunoiden
    uusiminen (parvekkeet tehty 2024)") or a sum ("noin 2000 €")."""
    for clause in _CLAUSE_RE.split(text):
        if done_clause(clause):
            continue
        match = YEARS_RE.search(clause)
        if match:
            return f"{match.group(1)}-{match.group(2)}" if match.group(2) else match.group(1)
    return ""


def clause_names_type(clause: str, rtype: str) -> bool:
    """The clause itself mentions work of the type."""
    folded = _fold(clause)
    return any(all(p.search(folded) for p in alt) for alt in _PATTERNS.get(rtype, ()))


def find_text_types(text: str | None) -> dict[str, dict]:
    """{type: {"timing", "evidence"}} for the types the text mentions. The
    year is the one in the same clause ("2027 ilmanvaihtokanavien puhdistus"),
    else the sentence's first one."""
    found: dict[str, dict] = {}
    for sentence in _SENTENCE_RE.split(text or ""):
        sentence = sentence.strip()
        if not sentence:
            continue
        for clause in _CLAUSE_RE.split(sentence):
            if done_clause(clause):
                continue  # "IV-kanavien puhdistus tehtiin 2014"
            folded = _fold(clause)
            for rtype, alternatives in _PATTERNS.items():
                if rtype in found or not any(all(p.search(folded) for p in alt) for alt in alternatives):
                    continue
                exclude = _EXCLUDE.get(rtype)
                if exclude is not None and exclude.search(folded):
                    continue
                found[rtype] = {
                    "timing": _timing(clause) or _timing(sentence),
                    "evidence": sentence[:2000],
                }
    return found


def add_text_types(listing: Listing) -> list[ListingRenovation]:
    """Add the text-found types the listing does not have yet. No commit."""
    from app.listings.services import _parse_year

    have = {r.remonttityyppi for r in listing.renovations}
    texts = [listing.tulevat_remontit or ""] + [r.evidence or "" for r in listing.renovations]
    added = []
    for text in texts:
        for rtype, hit in find_text_types(text).items():
            if rtype in have:
                continue
            have.add(rtype)
            renovation = ListingRenovation(
                remonttityyppi=rtype,
                confidence=TEXT_TYPE_CONFIDENCE,
                timing=hit["timing"] or None,
                timing_year=_parse_year(hit["timing"], low=2000),
                evidence=hit["evidence"],
            )
            listing.renovations.append(renovation)
            added.append(renovation)
    return added


# Where each type's backfill continues (listing id), kept in the scheduler
# process. The SQL hints are wider than the patterns ("%IV-%" also matches
# "aktiivi-"), so a hinted listing may stay without the type for good: without
# the cursor the same first `limit` rows were read again every run and later
# listings were never reached. A restart only starts the round from the top.
_BACKFILL_CURSOR: dict[str, int] = {}


def backfill_text_types(*, limit: int = 2000) -> int:
    """Listings analysed before these types existed: add the types their text
    mentions and match them to the profiles. Returns the number of listings
    changed. Each call reads the next `limit` hinted listings per type (in id
    order, wrapping around), so every one is reached. The hints are looser than
    the patterns, so the same listings would be read again on every call: the
    scheduler runs this once per start."""
    from sqlalchemy import or_

    from app.listings.services import match_listing

    changed = 0
    for rtype, hints in _SQL_HINTS.items():
        has_type = db.session.query(ListingRenovation.listing_id).filter(ListingRenovation.remonttityyppi == rtype)
        in_evidence = db.session.query(ListingRenovation.listing_id).filter(
            or_(*[ListingRenovation.evidence.ilike(hint) for hint in hints])
        )
        listings = (
            Listing.query.filter(
                Listing.is_active.is_(True),
                Listing.analysis_status == "done",
                Listing.id.notin_(has_type),
                or_(*[Listing.tulevat_remontit.ilike(hint) for hint in hints], Listing.id.in_(in_evidence)),
                Listing.id > _BACKFILL_CURSOR.get(rtype, 0),
            )
            .order_by(Listing.id)
            .limit(limit)
            .all()
        )
        # a short page ends the round: start from the top next time
        _BACKFILL_CURSOR[rtype] = listings[-1].id if len(listings) >= limit else 0
        for listing in listings:
            if add_text_types(listing):
                db.session.flush()
                match_listing(listing)
                changed += 1
    if changed:
        db.session.commit()
    return changed
