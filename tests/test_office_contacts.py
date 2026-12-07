"""One office manages many housing companies: the office's number reaches all
its listings without a number, a manager's own number never does."""

from app.extensions import db
from app.leads.models import Lead
from app.listings import contacts
from app.listings import target_services as targets
from app.listings.models import Listing, PropertyManagerOffice
from tests.test_targets import _listing, _login, _match_ids, _org, _profile


def _phones():
    return {l.taloyhtio: l.isannoitsija_puh for l in Listing.query.order_by(Listing.id)}


def test_a_managers_own_number_is_not_spread_but_a_shared_one_is(app):
    with app.app_context():
        _listing(1, taloyhtio="As Oy Yksi", isannoitsija="Kallio Isännöinti Oy", isannoitsija_henkilo="Aino Aho", isannoitsija_puh="040 111 1111")
        _listing(2, taloyhtio="As Oy Kaksi", isannoitsija="Kallio Isännöinti")
        db.session.commit()
        assert contacts.learn_office_phones() == 0
        assert contacts.apply_office_contacts()["listings"] == 0
        assert _phones()["As Oy Kaksi"] in (None, "")

        # two managers of another office answer at the same number: a switchboard
        _listing(3, taloyhtio="As Oy Kolme", isannoitsija="Vaihde Isännöinti Oy", isannoitsija_henkilo="Eero Esa", isannoitsija_puh="020 198 6700")
        _listing(4, taloyhtio="As Oy Neljä", isannoitsija="Vaihde Isännöinti Oy", isannoitsija_henkilo="Ida Ilo", isannoitsija_puh="020 198 6700")
        _listing(5, taloyhtio="As Oy Viisi", isannoitsija="VAIHDE ISÄNNÖINTI")
        db.session.commit()
        assert contacts.learn_office_phones() == 1
        assert contacts.apply_office_contacts() == {"listings": 1, "leads": 0}
        five = Listing.query.filter_by(taloyhtio="As Oy Viisi").one()
        assert five.isannoitsija_puh == "020 198 6700" and five.contact_source == contacts.OFFICE_SOURCE
        assert contacts.apply_office_contacts()["listings"] == 0  # nothing left to do


def test_saving_an_office_number_fills_listings_and_existing_leads(app, client):
    with app.app_context():
        from app.users.services import create_user
        from tests.test_targets import PASSWORD

        org, user = _org("office-save", role="admin")
        root = create_user("root-offices@test.com", PASSWORD, role="superadmin")
        root.totp_enabled = True
        _profile(org)
        _listing(1, taloyhtio="As Oy Liidi", isannoitsija="Retta Isännöinti Oy")
        _listing(2, taloyhtio="As Oy Kohde", isannoitsija="Retta Isännöinti")
        _listing(3, taloyhtio="As Oy Oma", isannoitsija="Retta Isännöinti Oy", isannoitsija_puh="040 222 2222")
        first = _match_ids(org)[:1]
        lead_id = targets.transfer_targets(org.id, first, assigned_to=user.id)["lead_ids"][0]
        db.session.commit()
        assert not db.session.get(Lead, lead_id).phone
        email = root.email
        db.session.commit()

        data = contacts.offices_missing_phone()
        assert len(data["rows"]) == 1 and data["rows"][0]["listings"] == 2 and data["rows"][0]["targets"] >= 1
        assert "Retta" in contacts.missing_offices_csv()

    _login(client, email)
    page = client.get("/admin/catalogue/offices").get_data(as_text=True)
    assert "Retta Isännöinti" in page and "2 kohdetta" in page
    done = client.post(
        "/admin/catalogue/offices/save", data={"name": "Retta Isännöinti Oy", "puhelin": "010 228 6000"}, follow_redirects=True
    ).get_data(as_text=True)
    assert "2 kohdetta sai numeron" in done and "1 liidiä päivitettiin" in done
    with app.app_context():
        assert PropertyManagerOffice.query.one().puhelin == "010 228 6000"
        phones = _phones()
        assert phones["As Oy Liidi"] == phones["As Oy Kohde"] == "010 228 6000"
        assert phones["As Oy Oma"] == "040 222 2222"  # the manager's own number stays
        assert db.session.get(Lead, lead_id).phone == "010 228 6000"
    bad = client.post("/admin/catalogue/offices/save", data={"name": "Retta Isännöinti Oy", "puhelin": "abc"}, follow_redirects=True)
    assert "Anna toimiston puhelinnumero." in bad.get_data(as_text=True)


def test_the_enricher_replaces_an_office_number_with_the_managers_own(app):
    from app.listings import services as svc

    with app.app_context():
        _listing(1, taloyhtio="As Oy Rikastus", isannoitsija="Oiva Isännöinti Oy")
        contacts.upsert_office({"name": "Oiva Isännöinti", "puhelin": "09 123 4567"})
        db.session.commit()
        assert contacts.apply_office_contacts()["listings"] == 1
        listing = Listing.query.one()
        svc.save_contacts(listing.id, {"status": "done", "phone": "040 333 3333", "source": "finder"})
        listing = Listing.query.one()
        assert listing.isannoitsija_puh == "040 333 3333" and listing.contact_source == "finder"


def test_a_chain_gets_the_number_of_the_unit_in_the_listings_city(app, client):
    from app.listings.models import PropertyManagerBranch
    from app.users.services import create_user
    from tests.test_targets import PASSWORD

    with app.app_context():
        root = create_user("root-branches@test.com", PASSWORD, role="superadmin")
        root.totp_enabled = True
        _listing(1, taloyhtio="As Oy Rauma", isannoitsija="Oiva Isännöinti Oy", kaupunki="Rauma")
        _listing(2, taloyhtio="As Oy Helsinki", isannoitsija="Oiva Isännöinti", kaupunki="Helsinki")
        _listing(3, taloyhtio="As Oy Pori", isannoitsija="Oiva Isännöinti Oy", kaupunki="Pori")
        db.session.commit()
        email = root.email
        cities = contacts.offices_missing_phone()["rows"][0]["cities"]
        assert sorted(cities) == [("Helsinki", 1), ("Pori", 1), ("Rauma", 1)]

    _login(client, email)
    page = client.get("/admin/catalogue/offices").get_data(as_text=True)
    assert 'name="kaupunki"' in page and "Rauma (1)" in page
    done = client.post(
        "/admin/catalogue/offices/save",
        data={"name": "Oiva Isännöinti Oy", "puhelin": "010 755 6250", "kaupunki": "Rauma"},
        follow_redirects=True,
    ).get_data(as_text=True)
    assert "Oiva Isännöinti Oy (Rauma): numero tallennettu. 1 kohdetta sai numeron" in done
    with app.app_context():
        phones = _phones()
        assert phones["As Oy Rauma"] == "010 755 6250"
        assert not phones["As Oy Helsinki"] and not phones["As Oy Pori"]  # other cities are left alone
        assert not PropertyManagerOffice.query.one().puhelin and PropertyManagerBranch.query.one().city == "Rauma"

        # the same from a CSV: one row per city, and a row without a city for the rest
        csv_bytes = (
            "isannointitoimisto;puhelin;kohteiden_kaupunki\r\n"
            "Oiva Isännöinti Oy;010 755 6043;Helsinki\r\n"
            "Oiva Isännöinti Oy;010 755 6000;\r\n"
        ).encode("utf-8")
        contacts.import_offices(contacts.parse_office_csv(csv_bytes))
        assert contacts.apply_office_contacts()["listings"] == 2
        phones = _phones()
        assert phones["As Oy Helsinki"] == "010 755 6043" and phones["As Oy Pori"] == "010 755 6000"
        assert phones["As Oy Rauma"] == "010 755 6250"


def test_the_filled_list_is_imported_on_the_numbers_page(app, client):
    import io

    from app.users.services import create_user
    from tests.test_targets import PASSWORD

    with app.app_context():
        root = create_user("root-office-import@test.com", PASSWORD, role="superadmin")
        root.totp_enabled = True
        _listing(1, taloyhtio="As Oy Tuonti", isannoitsija="Vakka Isännöinti Oy")
        db.session.commit()
        email = root.email

    _login(client, email)
    assert 'name="next" value="offices"' in client.get("/admin/catalogue/offices").get_data(as_text=True)
    data = {"next": "offices", "file": (io.BytesIO("isannointitoimisto;puhelin\r\nVakka Isännöinti Oy;040 840 2987\r\n".encode()), "lista.csv")}
    response = client.post("/admin/catalogue/offices/import", data=data, content_type="multipart/form-data")
    assert response.status_code == 302 and response.headers["Location"].endswith("/admin/catalogue/offices")
    page = client.get("/admin/catalogue/offices").get_data(as_text=True)
    assert "1 kohdetta sai toimiston numeron" in page
    with app.app_context():
        assert _phones()["As Oy Tuonti"] == "040 840 2987"


def test_an_office_list_in_the_listing_import_says_where_it_belongs(app):
    import pytest

    from app.listings.import_services import parse_listing_csv
    from app.listings.services import ListingServiceError

    with pytest.raises(ListingServiceError) as error:
        parse_listing_csv("isannointitoimisto;puhelin\r\nVakka Isännöinti Oy;040 840 2987\r\n".encode())
    assert "isännöintitoimistojen lista" in error.value.message
