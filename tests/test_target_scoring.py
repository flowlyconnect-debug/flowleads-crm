"""Kohteet score: targets are sorted best first (app/listings/scoring.py)."""

from datetime import timedelta

from app.extensions import db
from app.listings import scoring
from app.listings import services as svc
from app.listings import target_services as targets
from app.listings.models import Listing, ListingMatch, ListingRenovation
from tests.test_targets import LOCK, NOW, _listing, _login, _org, _profile


def _renovation(*, confidence=80, year=None):
    return ListingRenovation(remonttityyppi=LOCK, confidence=confidence, timing_year=year)


def _plain_listing(**fields):
    data = dict(source="oikotie", external_id="x", maakunta="Uusimaa", first_seen_at=NOW, published_at=NOW)
    data.update(fields)
    return Listing(**data)


def _score_of(listing):
    return ListingMatch.query.filter_by(listing_id=listing.id).one().score


# --- scoring rules -----------------------------------------------------------


def test_sooner_renovation_scores_higher(app):
    listing = _plain_listing()
    this_year = scoring.score_target(listing, _renovation(year=NOW.year), now=NOW)
    next_year = scoring.score_target(listing, _renovation(year=NOW.year + 1), now=NOW)
    far = scoring.score_target(listing, _renovation(year=NOW.year + 8), now=NOW)
    unknown = scoring.score_target(listing, _renovation(year=None), now=NOW)
    assert this_year.total > next_year.total > unknown.total > far.total


def test_contact_and_freshness_raise_the_score(app):
    renovation = _renovation(year=NOW.year + 1)
    bare = scoring.score_target(_plain_listing(), renovation, now=NOW)
    named = scoring.score_target(_plain_listing(isannoitsija="Isännöinti Oy"), renovation, now=NOW)
    reachable = scoring.score_target(_plain_listing(isannoitsija_puh="040 123"), renovation, now=NOW)
    old = scoring.score_target(
        _plain_listing(published_at=NOW - timedelta(days=200)), renovation, now=NOW
    )
    assert reachable.total > named.total > bare.total > old.total


def test_score_is_capped_and_levels(app):
    best = scoring.score_target(
        _plain_listing(isannoitsija_email="a@b.fi"), _renovation(confidence=100, year=NOW.year), now=NOW
    )
    assert best.total == 100 and best.level == "hot"
    weak = scoring.score_target(
        _plain_listing(published_at=NOW - timedelta(days=365)), _renovation(confidence=40, year=NOW.year + 9), now=NOW
    )
    assert weak.level == "low"
    assert "Ajankohta" in best.summary and len(best.parts) == 4


def test_without_renovation_the_stored_confidence_counts(app):
    result = scoring.score_target(_plain_listing(), None, confidence=100, now=NOW)
    assert dict((p.label, p.points) for p in result.parts)["Varmuus"] == 30


# --- stored on matches and used for sorting ----------------------------------


def test_match_stores_score_and_best_target_comes_first(app):
    with app.app_context():
        org, _ = _org("score-sort")
        _profile(org)
        weak = _listing("1", renovations=((LOCK, 65),))
        strong = _listing(
            "2",
            renovations=((LOCK, 95),),
            isannoitsija_puh="040 1",
            published_at=NOW - timedelta(days=60),
        )
        assert _score_of(strong) > _score_of(weak) > 0

        best_first = [m.listing_id for m in targets.list_targets(org.id).items]
        assert best_first == [strong.id, weak.id]
        newest_first = [m.listing_id for m in targets.list_targets(org.id, sort="new").items]
        assert newest_first == [weak.id, strong.id]


def test_contacts_arriving_raise_the_score(app):
    with app.app_context():
        org, _ = _org("score-contact")
        _profile(org)
        listing = _listing("1")
        before = _score_of(listing)
        svc.save_contacts(listing.id, {"status": "done", "isannoitsija": "Isä Oy", "phone": "040 9"})
        assert _score_of(listing) == before + 15


def test_rematch_scores_new_matches(app):
    with app.app_context():
        org, _ = _org("score-rematch")
        listing = _listing("1", renovations=((LOCK, 90),))
        profile = _profile(org)
        assert svc.rematch_profile(profile) == 1
        assert _score_of(listing) > 0


def test_daily_rescore_follows_time(app):
    with app.app_context():
        org, _ = _org("score-time")
        _profile(org)
        listing = _listing("1")
        fresh = _score_of(listing)
        assert scoring.rescore_pending_matches(now=NOW + timedelta(days=120)) == 1
        assert _score_of(listing) == fresh - 15
        assert scoring.rescore_pending_matches(now=NOW + timedelta(days=120)) == 0


def test_rescore_cli(app, runner):
    with app.app_context():
        org, _ = _org("score-cli")
        _profile(org)
        listing_id = _listing("1").id
        ListingMatch.query.filter_by(listing_id=listing_id).update({"score": 0})
        db.session.commit()
    result = runner.invoke(args=["rescore-targets"])
    assert result.exit_code == 0 and "1 muuttui" in result.output
    with app.app_context():
        assert _score_of(db.session.get(Listing, listing_id)) > 0


# --- page ----------------------------------------------------------------------


def test_page_shows_scores_and_sort_choice(app, client):
    with app.app_context():
        org, user = _org("score-page")
        email = user.email
        _profile(org)
        _listing("1", renovations=((LOCK, 100),), isannoitsija_email="i@isannointi.fi")
        _listing("2", renovations=((LOCK, 61),), published_at=NOW - timedelta(days=300))
        for renovation in ListingRenovation.query.all():
            renovation.timing_year = NOW.year
        db.session.commit()
        scoring.rescore_pending_matches()
    _login(client, email)

    html = client.get("/targets").get_data(as_text=True)
    assert "Parhaat ensin" in html and "Uusimmat ensin" in html
    assert "target-score--hot" in html and "Kuuma kohde" in html
    assert html.index("As Oy Kohde 1") < html.index("As Oy Kohde 2")

    html = client.get("/targets?sort=new").get_data(as_text=True)
    assert '<option value="new" selected>' in html
    assert html.index("As Oy Kohde 1") < html.index("As Oy Kohde 2")  # also the newest

    assert client.get("/targets?sort=bogus").status_code == 200


def test_actions_keep_the_sort(app, client):
    with app.app_context():
        org, user = _org("score-keep")
        email = user.email
        _profile(org)
        _listing("1")
        match_id = ListingMatch.query.filter_by(organization_id=org.id).one().id
    _login(client, email)
    response = client.post("/targets/dismiss", data={"single_id": match_id, "sort": "new"})
    assert response.status_code == 302 and "sort=new" in response.headers["Location"]
