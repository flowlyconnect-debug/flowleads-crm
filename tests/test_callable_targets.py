"""Customer feedback 22.12.2026: too many targets nobody can call. Kohteet
opens with the ones that have a phone number; the rest are in their own tab."""

from app.extensions import db
from app.listings import target_services as targets
from app.listings.models import Listing, ListingMatch
from tests.test_targets import _listing, _login, _match_ids, _org, _profile


def _setup(slug):
    org, user = _org(slug)
    _profile(org)
    with_phone = _listing(1, taloyhtio="As Oy Soitettava")
    without = _listing(2, taloyhtio="As Oy Numeroton")
    with_phone.isannoitsija_puh = "040 123 4567"
    without.isannoitsija_puh = None
    db.session.commit()
    return org, user, with_phone, without


def _names(org_id, segment):
    return {m.listing.taloyhtio for m in targets.list_targets(org_id, segment=segment).items}


def test_main_list_is_split_by_phone(app):
    with app.app_context():
        org, _, _, without = _setup("split")
        assert _names(org.id, "callable") == {"As Oy Soitettava"}
        assert _names(org.id, "nophone") == {"As Oy Numeroton"}
        assert _names(org.id, "main") == {"As Oy Soitettava", "As Oy Numeroton"}
        assert targets.count_available(org.id) == 1

        without.hallitus_pj_puh = "050 765 4321"  # the board chair can be called too
        db.session.commit()
        assert targets.count_available(org.id) == 2
        assert _names(org.id, "nophone") == set()


def test_number_on_any_listing_of_the_company_counts(app):
    with app.app_context():
        org, _, with_phone, without = _setup("company")
        without.taloyhtio = with_phone.taloyhtio  # another apartment of the same company
        db.session.commit()
        assert without.company_key == with_phone.company_key
        assert targets.count_targets(org.id, segment="callable") == 1
        assert targets.count_targets(org.id, segment="nophone") == 0


def test_listing_without_a_company_key_is_in_exactly_one_list(app):
    with app.app_context():
        org, _, _, without = _setup("nokey")
        db.session.query(Listing).filter_by(id=without.id).update({"company_key": None})
        db.session.commit()
        assert targets.count_targets(org.id, segment="nophone") == 1
        assert targets.count_targets(org.id, segment="callable") == 1


def test_page_opens_with_callable_targets_and_links_to_the_rest(app, client):
    with app.app_context():
        _, user, _, _ = _setup("page")
        email = user.email
    _login(client, email)
    page = client.get("/targets").get_data(as_text=True)
    assert "As Oy Soitettava" in page and "As Oy Numeroton" not in page
    assert "Numero puuttuu" in page
    rest = client.get("/targets?tab=nophone").get_data(as_text=True)
    assert "As Oy Numeroton" in rest and "As Oy Soitettava" not in rest
    assert client.get("/targets/map?tab=nophone").status_code == 200


def test_page_counts_callable_targets_once(app, client, monkeypatch):
    with app.app_context():
        _, user, _, _ = _setup("once")
        email = user.email
    _login(client, email)
    segments = []
    real = targets.count_targets

    def counted(organization_id, status="pending", segment="main"):
        segments.append(segment)
        return real(organization_id, status, segment=segment)

    monkeypatch.setattr(targets, "count_targets", counted)
    assert client.get("/targets").status_code == 200
    assert segments.count("callable") == 1  # the page and the sidebar share it


def test_search_tells_about_hits_without_a_number(app, client):
    with app.app_context():
        _, user, _, _ = _setup("search")
        email = user.email
    _login(client, email)
    page = client.get("/targets?search=Numeroton").get_data(as_text=True)
    assert "Ei soitettavia kohteita näillä rajauksilla" in page
    assert "Näytä ilman numeroa" in page
    assert "tab=nophone" in page and "search=Numeroton" in page
    both = client.get("/targets?search=As+Oy").get_data(as_text=True)
    assert "As Oy Soitettava" in both and "lisäksi 1 kohde ilman puhelinnumeroa" in both


def test_everything_is_listed_while_nothing_is_callable(app, client):
    with app.app_context():
        org, user, with_phone, _ = _setup("none")
        with_phone.isannoitsija_puh = "  "
        db.session.commit()
        email = user.email
        assert targets.count_available(org.id) == 2
    _login(client, email)
    for url in ("/targets", "/targets?tab=nophone"):
        page = client.get(url).get_data(as_text=True)
        assert "As Oy Soitettava" in page and "As Oy Numeroton" in page
        assert "Numero puuttuu" not in page


def test_moving_a_target_from_the_nophone_tab_returns_there(app, client):
    with app.app_context():
        org, user, _, without = _setup("move")
        email = user.email
        match_id = ListingMatch.query.filter_by(listing_id=without.id).one().id
    _login(client, email)
    response = client.post("/targets/dismiss", data={"single_id": str(match_id), "tab": "nophone"})
    assert response.status_code == 302 and "tab=nophone" in response.location
