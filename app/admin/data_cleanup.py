"""Remove data that has gone stale. Operator tool behind `flask cleanup-data`.

Never touches anything a customer has made into a lead: leads, their tasks and
activities, and matches that became or joined a lead stay as they are. Only
waiting targets are handled, and those are hidden ("Liian myöhässä"), not
deleted: a deleted match would be recreated by the next rematch, a hidden one
stays out of Kohteet and the customer can still restore it.

- pending targets whose every renovation was due before this year
  (skipped when the organization already has a lead for the same listing or
  housing company: the merge job joins those to the lead)
- Oikotie crawl cursors that never completed a crawl (Oikotie blocks n8n)
- customer invites that expired or were revoked without being accepted
- password reset tokens that are used or expired
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import and_, exists, or_
from sqlalchemy.orm import aliased

from app.extensions import db

TOO_LATE = "too_late"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _past_target_matches(year: int):
    from app.listings.models import Listing, ListingMatch, ListingRenovation

    current_renovation = exists().where(
        ListingRenovation.listing_id == ListingMatch.listing_id,
        or_(ListingRenovation.timing_year.is_(None), ListingRenovation.timing_year >= year),
    )
    any_renovation = exists().where(ListingRenovation.listing_id == ListingMatch.listing_id)

    # Anything of this organization already made into a lead for the same
    # listing or the same housing company stays untouched.
    other_match = aliased(ListingMatch)
    other_listing = aliased(Listing)
    own_listing = aliased(Listing)
    has_lead = exists().where(
        other_match.organization_id == ListingMatch.organization_id,
        other_match.id != ListingMatch.id,
        other_match.lead_id.isnot(None),
        other_listing.id == other_match.listing_id,
        own_listing.id == ListingMatch.listing_id,
        or_(
            other_match.listing_id == ListingMatch.listing_id,
            and_(own_listing.company_key.isnot(None), other_listing.company_key == own_listing.company_key),
        ),
    )
    return ListingMatch.query.filter(
        ListingMatch.status == "pending",
        ListingMatch.lead_id.is_(None),
        any_renovation,
        ~current_renovation,
        ~has_lead,
    )


def cleanup_stale_data(*, dry_run: bool = True, now: datetime | None = None) -> dict:
    """Returns {what: rows}. Does not commit; with dry_run nothing changes."""
    from app.admin.models import CustomerInvite
    from app.auth.models import PasswordResetToken
    from app.listings.models import CrawlState

    now = now or _now()
    counts: dict[str, int] = {}

    matches = _past_target_matches(now.year)
    counts["kohteet piilotettu (remontit menneet)"] = matches.count()
    if not dry_run:
        for match in matches.all():
            match.status = "dismissed"
            match.dismissed_at = now
            match.dismiss_reason = TOO_LATE

    crawl = CrawlState.query.filter(
        CrawlState.source == "oikotie",
        CrawlState.full_completed_at.is_(None),
        CrawlState.last_incremental_at.is_(None),
    )
    counts["listing_crawl_state (Oikotie, ei onnistuneita ajoja)"] = crawl.count()

    invites = CustomerInvite.query.filter(
        CustomerInvite.accepted_at.is_(None),
        or_(CustomerInvite.revoked_at.isnot(None), CustomerInvite.expires_at < now),
    )
    counts["customer_invites (vanhentuneet, hyväksymättä)"] = invites.count()

    tokens = PasswordResetToken.query.filter(
        or_(PasswordResetToken.used_at.isnot(None), PasswordResetToken.expires_at < now)
    )
    counts["password_reset_tokens (käytetyt tai vanhentuneet)"] = tokens.count()

    if not dry_run:
        for query in (crawl, invites, tokens):
            query.delete(synchronize_session=False)
        db.session.flush()

    return {what: n for what, n in counts.items() if n}
