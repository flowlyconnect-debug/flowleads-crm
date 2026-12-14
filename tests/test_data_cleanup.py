"""`flask cleanup-data`: stale data goes, anything a customer made into a lead stays."""

from datetime import datetime, timedelta, timezone

from app.admin.data_cleanup import TOO_LATE, cleanup_stale_data
from app.admin.models import CustomerInvite
from app.auth.models import PasswordResetToken
from app.extensions import db
from app.leads.models import Lead
from app.listings import target_services as targets
from app.listings.models import CrawlState, ListingMatch, ListingRenovation
from app.users.models import AuditLog
from tests.test_targets import _listing, _org, _profile

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)


def _target(org, ext, year, **fields):
    listing = _listing(ext, **fields)
    for renovation in ListingRenovation.query.filter_by(listing_id=listing.id):
        renovation.timing_year = year
    db.session.commit()
    return ListingMatch.query.filter_by(organization_id=org.id, listing_id=listing.id).one()


def test_past_targets_are_hidden_and_current_ones_kept(app):
    with app.app_context():
        org, _ = _org("cleanup-a")
        _profile(org)
        past = _target(org, 1, 2024)
        this_year = _target(org, 2, 2026)
        unknown = _target(org, 3, None)
        past_id, this_year_id, unknown_id = past.id, this_year.id, unknown.id

        counts = cleanup_stale_data(dry_run=True, now=NOW)
        db.session.rollback()
        assert counts == {"kohteet piilotettu (remontit menneet)": 1}
        assert db.session.get(ListingMatch, past_id).status == "pending"

        cleanup_stale_data(dry_run=False, now=NOW)
        db.session.commit()
        hidden = db.session.get(ListingMatch, past_id)
        assert hidden.status == "dismissed" and hidden.dismiss_reason == TOO_LATE
        assert db.session.get(ListingMatch, this_year_id).status == "pending"
        assert db.session.get(ListingMatch, unknown_id).status == "pending"
        # hidden, not deleted: the customer can still restore it
        assert targets.restore_targets(org.id, [past_id]) == 1


def test_nothing_made_into_a_lead_is_touched(app):
    with app.app_context():
        org, _ = _org("cleanup-b")
        _profile(org)
        # a past target the customer already moved to leads
        transferred = _target(org, 1, 2023, taloyhtio="As Oy Vanha")
        lead_id = targets.transfer_targets(org.id, [transferred.id])["lead_ids"][0]
        # another apartment of the same housing company, still waiting
        sibling = _target(org, 2, 2023, taloyhtio="As Oy Vanha")
        sibling_id = sibling.id
        assert sibling.status == "pending"
        # unrelated past target: the only thing to clean
        other = _target(org, 3, 2023, taloyhtio="As Oy Muu")
        other_id = other.id

        counts = cleanup_stale_data(dry_run=False, now=NOW)
        db.session.commit()

        assert counts == {"kohteet piilotettu (remontit menneet)": 1}
        assert db.session.get(Lead, lead_id) is not None
        made = ListingMatch.query.filter_by(lead_id=lead_id).one()
        assert made.status == "lead_created"
        assert db.session.get(ListingMatch, sibling_id).status == "pending"
        assert db.session.get(ListingMatch, other_id).status == "dismissed"


def test_dead_invites_tokens_and_crawl_cursors_are_deleted(app):
    with app.app_context():
        org, user = _org("cleanup-c")

        def invite(token, *, expires, accepted=None, revoked=None):
            db.session.add(
                CustomerInvite(
                    organization_id=org.id,
                    email=f"{token}@test.com",
                    token_hash=token,
                    allowed_features=[],
                    search_profile_name="P",
                    remonttityyppi="Putkiremontti",
                    expires_at=expires,
                    accepted_at=accepted,
                    revoked_at=revoked,
                )
            )

        invite("expired", expires=NOW - timedelta(days=1))
        invite("revoked", expires=NOW + timedelta(days=3), revoked=NOW)
        invite("accepted", expires=NOW - timedelta(days=9), accepted=NOW - timedelta(days=10))
        invite("open", expires=NOW + timedelta(days=3))

        for token, expires, used in (
            ("t-expired", NOW - timedelta(hours=1), None),
            ("t-used", NOW + timedelta(hours=1), NOW),
            ("t-open", NOW + timedelta(hours=1), None),
        ):
            db.session.add(PasswordResetToken(user_id=user.id, token_hash=token, expires_at=expires, used_at=used))

        db.session.add(CrawlState(source="oikotie", maakunta="Uusimaa", last_error="403 captcha"))
        db.session.add(CrawlState(source="oikotie", maakunta="Pirkanmaa", full_completed_at=NOW))
        db.session.commit()

        counts = cleanup_stale_data(dry_run=False, now=NOW)
        db.session.commit()

        assert counts == {
            "listing_crawl_state (Oikotie, ei onnistuneita ajoja)": 1,
            "customer_invites (vanhentuneet, hyväksymättä)": 2,
            "password_reset_tokens (käytetyt tai vanhentuneet)": 2,
        }
        assert sorted(i.token_hash for i in CustomerInvite.query) == ["accepted", "open"]
        assert [t.token_hash for t in PasswordResetToken.query] == ["t-open"]
        assert [c.maakunta for c in CrawlState.query] == ["Pirkanmaa"]


def test_cli_is_a_dry_run_without_yes(app, runner):
    with app.app_context():
        org, _ = _org("cleanup-d")
        _profile(org)
        match_id = _target(org, 1, 2020).id

    result = runner.invoke(args=["cleanup-data"])
    assert result.exit_code == 0, result.output
    assert "Kuiva-ajo" in result.output
    with app.app_context():
        assert db.session.get(ListingMatch, match_id).status == "pending"

    result = runner.invoke(args=["cleanup-data", "--yes"])
    assert result.exit_code == 0, result.output
    with app.app_context():
        assert db.session.get(ListingMatch, match_id).status == "dismissed"
        assert AuditLog.query.filter_by(action="stale_data_cleaned").count() == 1
