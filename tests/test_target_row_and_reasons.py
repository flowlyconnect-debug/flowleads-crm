"""Kohteet row (phone, source quote, size), the reason asked after hiding and
the digest email's list of new targets."""

from datetime import timedelta

from app.extensions import db
from app.listings import target_services as targets
from app.listings.models import HousingCompany, ListingMatch
from tests.test_targets import NOW, _listing, _login, _match_ids, _org, _profile


# --- why a target was hidden ---------------------------------------------------


def test_dismiss_reason_is_stored_and_cleared_on_restore(app):
    with app.app_context():
        org, _ = _org("reason")
        other, _ = _org("reasonother")
        _profile(org)
        _listing(1)
        ids = _match_ids(org)
        targets.dismiss_targets(org.id, ids)

        assert targets.set_dismiss_reason(org.id, ids, "not-a-reason") == 0
        assert targets.set_dismiss_reason(other.id, ids, "too_small") == 0  # another customer's target
        assert db.session.get(ListingMatch, ids[0]).dismiss_reason is None

        assert targets.set_dismiss_reason(org.id, ids, "too_small") == 1
        assert db.session.get(ListingMatch, ids[0]).dismiss_reason == "too_small"
        assert targets.dismiss_reason_counts(org.id) == {"too_small": 1}

        targets.restore_targets(org.id, ids)
        assert db.session.get(ListingMatch, ids[0]).dismiss_reason is None


def test_reason_cannot_be_set_on_a_target_that_is_not_hidden(app):
    with app.app_context():
        org, _ = _org("reasonpending")
        _profile(org)
        _listing(1)
        ids = _match_ids(org)
        assert targets.set_dismiss_reason(org.id, ids, "wrong_area") == 0
        assert db.session.get(ListingMatch, ids[0]).dismiss_reason is None


def test_page_asks_the_reason_once_after_hiding(app, client):
    with app.app_context():
        org, user = _org("reasonpage")
        _profile(org)
        _listing(1, taloyhtio="As Oy Syykoe")
        _listing(2, taloyhtio="As Oy Jää Listalle")
        email, org_id = user.email, org.id
        match_id = next(
            m.id for m in ListingMatch.query.filter_by(organization_id=org.id).all() if m.listing.taloyhtio == "As Oy Syykoe"
        )
    _login(client, email)
    assert "Miksi piilotit?" not in client.get("/targets").get_data(as_text=True)

    assert client.post("/targets/dismiss", data={"single_id": str(match_id)}).status_code == 302
    page = client.get("/targets").get_data(as_text=True)
    assert "Miksi piilotit?" in page and "Liian pieni kohde" in page
    assert f'name="match_ids" value="{match_id}"' in page
    # asked once: a reload does not repeat the question
    assert "Miksi piilotit?" not in client.get("/targets").get_data(as_text=True)

    response = client.post("/targets/dismiss-reason", data={"match_ids": [str(match_id)], "reason": "too_small"})
    assert response.status_code == 302
    with app.app_context():
        assert db.session.get(ListingMatch, match_id).dismiss_reason == "too_small"
        assert targets.count_targets(org_id, "dismissed") == 1
    hidden = client.get("/targets?tab=hidden").get_data(as_text=True)
    assert "piilotettu: liian pieni kohde" in hidden


# --- the row -------------------------------------------------------------------


def test_row_shows_phone_source_quote_and_size(app, client):
    with app.app_context():
        org, user = _org("rowfacts")
        _profile(org)
        listing = _listing(
            1,
            taloyhtio="As Oy Rivikoe",
            isannoitsija="Isännöinti Esimerkki Oy",
            isannoitsija_puh="040 123 4567",
        )
        company = HousingCompany(name="As Oy Rivikoe", municipality="Espoo", apartments=48)
        db.session.add(company)
        db.session.flush()
        if hasattr(listing, "housing_id"):
            listing.housing_id = company.id
        db.session.commit()
        has_housing = hasattr(listing, "housing_id")
        email = user.email
    _login(client, email)
    page = client.get("/targets").get_data(as_text=True)
    assert 'href="tel:0401234567"' in page and "040 123 4567" in page
    assert "”Lukitus uusitaan”" in page  # the source's own words, without opening the details
    if has_housing:
        assert "48 asuntoa" in page


def test_long_quote_is_cut_and_register_estimates_have_none(app):
    class Renovation:
        def __init__(self, evidence, is_estimate=False):
            self.evidence, self.is_estimate = evidence, is_estimate

    long_text = "Putkiremontti on päätetty yhtiökokouksessa. " * 10
    line = targets._evidence_line(Renovation(long_text))
    assert len(line) <= 140 and line.endswith("…")
    assert targets._evidence_line(Renovation("  Katto   uusitaan\n2027 ")) == "Katto uusitaan 2027"
    assert targets._evidence_line(Renovation("Rakennettu 1972, ei tietoa remontista", is_estimate=True)) == ""
    assert targets._evidence_line(None) == ""


# --- digest email --------------------------------------------------------------


def test_digest_email_lists_the_best_new_targets_without_contacts(app, monkeypatch):
    sent = []
    monkeypatch.setattr("app.email.services.send_system_message", lambda message: sent.append(message))
    with app.app_context():
        org, _ = _org("digestlist", role="admin")
        _profile(org)
        for index in range(1, 8):
            _listing(index, taloyhtio=f"As Oy Kooste {index}", isannoitsija_puh="040 555 0000", isannoitsija_email="isa@example.com")
        assert targets.send_target_digests(now=NOW + timedelta(minutes=5)) == 1

        rows = targets.new_target_rows(org.id, NOW - timedelta(days=1))
        assert len(rows) == targets.DIGEST_TOP
    assert len(sent) == 1
    message = sent[0]
    listed = [n for n in range(1, 8) if f"As Oy Kooste {n}" in message.html]
    assert len(listed) == targets.DIGEST_TOP
    assert "5 poimintaa uusista kohteista" in message.html
    assert "7 uutta" not in message.html + message.body + message.subject  # the batch size is never told
    assert message.html.count("/targets?target=") == message.body.count("/targets?target=") == targets.DIGEST_TOP
    assert f"As Oy Kooste {listed[0]}" in message.body
    # the email names the target and the reason, never the contact details
    for text in (message.html, message.body):
        assert "040 555 0000" not in text and "isa@example.com" not in text


def test_digest_email_escapes_names(app, monkeypatch):
    sent = []
    monkeypatch.setattr("app.email.services.send_system_message", lambda message: sent.append(message))
    with app.app_context():
        org, _ = _org("digestescape", role="admin")
        _profile(org)
        _listing(1, taloyhtio="As Oy <b>Lihava</b>")
        assert targets.send_target_digests(now=NOW + timedelta(minutes=5)) == 1
    assert "<b>Lihava</b>" not in sent[0].html and "&lt;b&gt;Lihava&lt;/b&gt;" in sent[0].html
    assert "1 uusi kohde" in sent[0].html
