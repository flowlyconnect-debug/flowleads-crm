"""Address-only catalogue targets named from the register (app/listings/naming.py)."""

from app.extensions import db
from app.listings.models import HousingCompany, Listing
from app.listings.naming import name_unnamed_listings, registry_company_for_address
from app.registry.models import RegistryHousingCompany


def _company(name, street, town, business_id):
    db.session.add(RegistryHousingCompany(name=name, street=street, municipality=town, business_id=business_id))
    db.session.commit()


def _listing(external_id, osoite, kaupunki, *, source="import", taloyhtio=None, active=True):
    listing = Listing(
        source=source,
        external_id=external_id,
        maakunta="Uusimaa",
        osoite=osoite,
        kaupunki=kaupunki,
        taloyhtio=taloyhtio,
        is_active=active,
        analysis_status="done",
    )
    db.session.add(listing)
    db.session.commit()
    return listing


def test_import_targets_get_the_company_registered_at_their_address(app):
    _company("Asunto Oy Sisarukset", "Sisaruskuja 8", "Alavus", "1111111-1")
    _company("Asunto Oy Raetie 10", "Wärtsilänkatu 61 B", "Järvenpää", "3333333-3")
    _company("Asunto Oy Raetie 17", "Wärtsilänkatu 61 B", "Järvenpää", "4444444-4")
    sisarukset = _listing("a", "Sisaruskuja 8 B 12", "Alavus")
    office = _listing("b", "Wärtsilänkatu 61", "Järvenpää")
    unknown = _listing("c", "Tuntematon 1", "Alavus")
    named = _listing("d", "Sisaruskuja 8", "Alavus", taloyhtio="As Oy Oma Nimi")
    gone = _listing("e", "Sisaruskuja 8", "Alavus", active=False)
    estimate = _listing("f", "Sisaruskuja 8", "Alavus", source="ryhti")

    dry = name_unnamed_listings(dry_run=True)
    assert dry["named"] == 1 and dry["examples"] == ["Alavus: Sisaruskuja 8 B 12 -> Asunto Oy Sisarukset"]
    db.session.expire_all()
    assert db.session.get(Listing, sisarukset.id).taloyhtio is None

    result = name_unnamed_listings()
    assert result == {"checked": 3, "named": 1, "examples": ["Alavus: Sisaruskuja 8 B 12 -> Asunto Oy Sisarukset"]}
    db.session.expire_all()
    listing = db.session.get(Listing, sisarukset.id)
    assert listing.taloyhtio == "Asunto Oy Sisarukset" and listing.ytunnus == "1111111-1"
    assert listing.company_name_key
    assert db.session.get(Listing, office.id).taloyhtio is None  # a manager's office names nobody
    assert db.session.get(Listing, unknown.id).taloyhtio is None
    assert db.session.get(Listing, named.id).taloyhtio == "As Oy Oma Nimi"  # never overwritten
    assert db.session.get(Listing, gone.id).taloyhtio is None
    assert db.session.get(Listing, estimate.id).taloyhtio is None

    assert name_unnamed_listings()["named"] == 0  # idempotent


def test_the_shared_taloyhtio_name_is_used_first(app):
    housing = HousingCompany(name="Asunto Oy Petäjä", business_id="0123456-7", municipality="Helsinki")
    db.session.add(housing)
    db.session.commit()
    listing = _listing("g", "Toinen linja 13", "Helsinki", source="lupapiste")
    listing.housing_id = housing.id
    db.session.commit()

    assert name_unnamed_listings(sources=["import"])["named"] == 0
    assert name_unnamed_listings(sources=["lupapiste"])["named"] == 1
    db.session.expire_all()
    named = db.session.get(Listing, listing.id)
    assert named.taloyhtio == "Asunto Oy Petäjä" and named.ytunnus == "0123456-7"


def test_ranges_letters_and_names_that_place_the_company_elsewhere(app):
    _company("Asunto Oy Pekura", "Arvelantie 6-8", "Eurajoki", "2222222-2")
    _company("Asunto Oy Kotikulma", "Kotikatu 4 A", "Kuopio", "5555555-5")
    _company("Asunto Oy Tampereen Rinne", "Rantatie 3", "Nokia", "6666666-6")
    _company("Asunto Oy Metsäkummuntie 10", "Puijonkatu 13", "Kuopio", "7777777-7")

    def name(address, town):
        found = registry_company_for_address(address, town)
        return found and found["name"]

    assert name("Arvelantie 7", "Eurajoki") == "Asunto Oy Pekura"
    assert name("Arvelantie 9", "Eurajoki") is None
    assert name("Kotikatu 4", "Kuopio") == "Asunto Oy Kotikulma"
    assert name("Kotikatu 4 a", "kuopio") == "Asunto Oy Kotikulma"
    assert name("Kotikatu 4 B", "Kuopio") is None
    assert name("Rantatie 3", "Nokia") is None
    assert name("Puijonkatu 13", "Kuopio") is None
    assert name("", "Kuopio") is None and name("Kotikatu 4", "") is None


def test_scheduler_runs_naming_by_default(app):
    from app.scheduler import register_scheduler_jobs

    class Fake:
        def __init__(self):
            self.jobs = {}

        def add_job(self, func, _trigger, id, **_kwargs):  # noqa: A002
            self.jobs[id] = func

    on = Fake()
    register_scheduler_jobs(on, app)
    assert "listing_naming" in on.jobs
    on.jobs["listing_naming"]()  # runs without error on an empty catalogue

    app.config["LISTING_NAMING_ENABLED"] = False
    off = Fake()
    register_scheduler_jobs(off, app)
    assert "listing_naming" not in off.jobs


def test_cli_dry_run_changes_nothing(app):
    _company("Asunto Oy Sisarukset", "Sisaruskuja 8", "Alavus", "1111111-1")
    listing = _listing("h", "Sisaruskuja 8", "Alavus")
    out = app.test_cli_runner().invoke(args=["name-listings", "--dry-run"]).output
    assert "nimettävissä 1" in out and "Kuiva-ajo" in out
    db.session.expire_all()
    assert db.session.get(Listing, listing.id).taloyhtio is None
