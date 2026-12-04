"""Target score for the Kohteet page: which waiting targets a salesperson should
take first.

The score (0-100) is stored on `ListingMatch.score` so the page can sort the
whole list in SQL. It depends on the renovation the match was made for (the
profile's best one), so it is computed per match:

    Ajankohta   max 40  how soon the renovation is (timing_year)
    Varmuus     max 30  AI confidence that the renovation is coming
    Yhteystieto max 15  isännöitsijä phone / email known
    Tuoreus     max 15  how recently the listing appeared

Unknown values get a middle score, never zero, so a listing is not buried just
because the ad did not say when the renovation happens. Time-dependent parts
are refreshed daily (`rescore_pending_matches`, scheduler job target_rescore).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy.orm import joinedload

from app.extensions import db
from app.listings.models import Listing, ListingMatch, ListingRenovation

HOT_SCORE = 70
GOOD_SCORE = 50

_TIMING_UNKNOWN = 15
_BATCH = 500


@dataclass(frozen=True)
class ScorePart:
    label: str
    points: int
    max_points: int
    detail: str


@dataclass(frozen=True)
class TargetScore:
    total: int
    parts: tuple[ScorePart, ...]

    @property
    def level(self) -> str:
        if self.total >= HOT_SCORE:
            return "hot"
        if self.total >= GOOD_SCORE:
            return "good"
        return "low"

    @property
    def summary(self) -> str:
        """One line per part, for the score badge tooltip."""
        return "\n".join(f"{p.label}: {p.points}/{p.max_points} ({p.detail})" for p in self.parts)


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _timing_part(renovation: ListingRenovation | None, now: datetime) -> ScorePart:
    year = renovation.timing_year if renovation else None
    if year is None:
        return ScorePart("Ajankohta", _TIMING_UNKNOWN, 40, "ei tiedossa")
    ahead = year - now.year
    if ahead < 0:
        # mentioned year already passed: planned, possibly delayed, still relevant
        points, detail = 30, f"{year}, aiemmin suunniteltu"
    elif ahead == 0:
        points, detail = 40, f"{year}, tänä vuonna"
    elif ahead == 1:
        points, detail = 35, f"{year}, ensi vuonna"
    elif ahead == 2:
        points, detail = 25, str(year)
    elif ahead <= 4:
        points, detail = 12, str(year)
    else:
        points, detail = 5, str(year)
    return ScorePart("Ajankohta", points, 40, detail)


def _confidence_part(renovation: ListingRenovation | None, fallback: int) -> ScorePart:
    confidence = renovation.confidence if renovation else fallback
    confidence = max(0, min(100, int(confidence or 0)))
    return ScorePart("Varmuus", round(confidence * 30 / 100), 30, f"{confidence} %")


def _contact_part(listing: Listing) -> ScorePart:
    if listing.has_contact:
        return ScorePart("Yhteystieto", 15, 15, "isännöitsijän yhteystiedot saatavilla")
    if (listing.isannoitsija or "").strip():
        return ScorePart("Yhteystieto", 7, 15, "isännöitsijä tiedossa")
    return ScorePart("Yhteystieto", 0, 15, "puuttuu")


def _freshness_part(listing: Listing, now: datetime) -> ScorePart:
    seen = _aware(listing.published_at) or _aware(listing.first_seen_at)
    if seen is None:
        return ScorePart("Tuoreus", 5, 15, "ei tiedossa")
    days = max(0, (now - seen).days)
    if days <= 7:
        points = 15
    elif days <= 30:
        points = 10
    elif days <= 90:
        points = 5
    else:
        points = 0
    return ScorePart("Tuoreus", points, 15, f"{days} pv sitten")


def score_target(
    listing: Listing,
    renovation: ListingRenovation | None,
    *,
    confidence: int = 0,
    now: datetime | None = None,
) -> TargetScore:
    """Score a listing for the renovation a profile matched it on.
    `confidence` is used when the renovation is not known (stored match)."""
    now = _aware(now) or datetime.now(timezone.utc)
    parts = (
        _timing_part(renovation, now),
        _confidence_part(renovation, confidence),
        _contact_part(listing),
        _freshness_part(listing, now),
    )
    return TargetScore(total=sum(p.points for p in parts), parts=parts)


def match_renovation(match: ListingMatch, *, now: datetime | None = None) -> ListingRenovation | None:
    """The renovation the match stands for: the profile's best one, or the
    listing's most confident one when the profile no longer selects any."""
    from app.listings.services import _best_renovation

    listing = match.listing
    renovation = _best_renovation(match.profile, listing, now=now) if match.profile else None
    if renovation is None and listing.renovations:
        renovation = max(listing.renovations, key=lambda r: r.confidence)
    return renovation


def score_match(match: ListingMatch, *, now: datetime | None = None) -> TargetScore:
    return score_target(
        match.listing, match_renovation(match, now=now), confidence=match.confidence, now=now
    )


def apply_score(match: ListingMatch, *, now: datetime | None = None) -> int:
    match.score = score_match(match, now=now).total
    return match.score


def rescore_listing_matches(listing: Listing, *, now: datetime | None = None) -> int:
    """Refresh the waiting matches of one listing (e.g. after contacts arrived)."""
    matches = ListingMatch.query.filter_by(listing_id=listing.id, status="pending").all()
    for match in matches:
        apply_score(match, now=now)
    return len(matches)


def rescore_pending_matches(*, now: datetime | None = None) -> int:
    """Refresh every waiting target's score (timing and freshness change with
    time). Returns how many scores changed."""
    changed = 0
    last_id = 0
    while True:
        batch = (
            ListingMatch.query.filter(ListingMatch.status == "pending", ListingMatch.id > last_id)
            .options(
                joinedload(ListingMatch.listing).selectinload(Listing.renovations),
                joinedload(ListingMatch.profile),
            )
            .order_by(ListingMatch.id.asc())
            .limit(_BATCH)
            .all()
        )
        if not batch:
            break
        for match in batch:
            old = match.score
            if apply_score(match, now=now) != old:
                changed += 1
        last_id = batch[-1].id
        db.session.commit()
    return changed
