"""One-time restore of the targets the stricter matching removed (3.12.2026).

The first scheduler runs after the 18.11. release (PR #46) matched listings
again with PAST_RENOVATIONS_EXCLUDED on and deleted 390 pending matches that
customers already saw: a renovation dated more than a year back, or a type the
housing company's outlook dropped. The rule is off since PR #47; this puts the
deleted targets back.

A removed target is a (profile, listing) the old rules want and the strict ones
do not, with no match of the profile on the listing. Each organization gets
back at most the number it lost (EXPECTED_REMOVED, measured from production
before and after); when more qualify, nothing is restored for it and the counts
are logged, so no target appears that the customer never had. The restored
matches are dated before the latest digests and saved-search notices, so no
"new targets" mail or badge comes from them.

Runs once (an audit row marks it done) from the scheduler; `dry_run` only counts.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from app.extensions import db

logger = logging.getLogger(__name__)

AUDIT_ACTION = "targets_restored_2026_12_03"

# pending targets per organization: production 3.12.2026 15:32 UTC (before) minus 16:29 UTC (after)
EXPECTED_REMOVED: dict[int, int] = {21: 26, 22: 74, 23: 69, 24: 69, 25: 52, 26: 74, 27: 26}


def already_restored() -> bool:
    from app.users.models import AuditLog

    return db.session.query(AuditLog.id).filter(AuditLog.action == AUDIT_ACTION).first() is not None


def removed_targets(*, now: datetime | None = None) -> dict[int, list[tuple]]:
    """{organization_id: [(profile, listing, renovation), ...]} the strict rule removed."""
    from sqlalchemy.orm import selectinload

    from app.listings.models import HousingCompany, Listing, ListingMatch
    from app.listings.services import _active_profiles, _profile_wants

    now = now or datetime.now(timezone.utc)
    listings = (
        Listing.query.options(
            selectinload(Listing.renovations), selectinload(Listing.housing).selectinload(HousingCompany.outlook)
        )
        .filter(Listing.is_active.is_(True), Listing.analysis_status == "done", Listing.is_estimate.is_(False))
        .all()
    )
    found: dict[int, list[tuple]] = {}
    for profile in _active_profiles():
        have = {
            listing_id
            for (listing_id,) in db.session.query(ListingMatch.listing_id).filter(ListingMatch.profile_id == profile.id)
        }
        for listing in listings:
            if listing.id in have or not listing.renovations:
                continue
            renovation = _profile_wants(profile, listing, now=now, strict=False)
            if renovation is None:
                continue
            if _profile_wants(profile, listing, now=now, strict=True) is not None:
                continue  # the strict rule wants it too: it was not removed by it
            found.setdefault(profile.organization_id, []).append((profile, listing, renovation))
    return found


def restore_removed_targets(*, dry_run: bool = False, now: datetime | None = None) -> dict:
    """Put the removed targets back. Returns {"restored": {org: n}, "skipped": {org: n}}."""
    from app.core.audit import log_audit
    from app.listings.models import ListingMatch
    from app.listings.services import _initial_rating

    now = now or datetime.now(timezone.utc)
    result: dict = {"restored": {}, "skipped": {}}
    if already_restored():
        return result
    # older than any digest / saved-search notice: not "new"
    oldest_new = now - timedelta(days=2)
    for organization_id, rows in removed_targets(now=now).items():
        expected = EXPECTED_REMOVED.get(organization_id, 0)
        if len(rows) > expected:
            result["skipped"][organization_id] = len(rows)
            continue
        result["restored"][organization_id] = len(rows)
        if dry_run:
            continue
        for profile, listing, renovation in rows:
            seen = listing.first_seen_at or listing.published_at or oldest_new
            if seen.tzinfo is None:
                seen = seen.replace(tzinfo=timezone.utc)
            when = min(seen, oldest_new)
            score, tier = _initial_rating(organization_id, listing, now)
            db.session.add(
                ListingMatch(
                    organization_id=organization_id,
                    profile_id=profile.id,
                    listing_id=listing.id,
                    status="pending",
                    confidence=renovation.confidence,
                    created_at=when,
                    released_at=when,
                    score=score,
                    tier=tier,
                )
            )
    if dry_run:
        db.session.rollback()
        return result
    log_audit(
        AUDIT_ACTION,
        target_type="listing_matches",
        metadata={
            "restored": {str(k): v for k, v in result["restored"].items()},
            "skipped": {str(k): v for k, v in result["skipped"].items()},
        },
    )
    db.session.commit()
    logger.info("Restored removed targets: %s (skipped: %s)", result["restored"], result["skipped"])
    return result
