"""End-to-end check of the three catalogue workflows against a real FlowLeads
server: n8n/workflows/flowleads-{crawler,analyzer,enricher}.json are executed
node by node by tests/n8n_sim/executor.js (a small n8n emulator), with
Oikotie / Finder / Asiakastieto / OpenAI mocked in tests/n8n_sim/mocks.js.

Skipped when Node.js is not installed.
"""

import json
import os
import shutil
import subprocess
import threading
from pathlib import Path

import pytest
from werkzeug.serving import make_server

ROOT = Path(__file__).resolve().parents[1]
SIM = ROOT / "tests" / "n8n_sim"
WORKFLOWS = ROOT / "n8n" / "workflows"
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(NODE is None, reason="Node.js not installed")


@pytest.fixture
def live_crm(tmp_path):
    from app import create_app
    from app.config import TESTING_EMAIL_DEFAULTS, TestingConfig, _env_or_default, apply_testing_defaults
    from app.extensions import db

    os.environ["FLASK_ENV"] = "testing"
    for key, default in TESTING_EMAIL_DEFAULTS.items():
        os.environ[key] = _env_or_default(key, default)

    class E2EConfig(TestingConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{tmp_path / 'e2e.db'}"
        SERVER_NAME = None
        # the workflows are checked end to end, down to the enriched lead
        LISTING_AUTO_CREATE_LEADS = True

    app = create_app(E2EConfig)
    apply_testing_defaults(app)
    app.config["SERVER_NAME"] = None
    with app.app_context():
        db.create_all()

    server = make_server("127.0.0.1", 0, app, threaded=False)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield app, f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        with app.app_context():
            db.session.remove()
            db.drop_all()


def _workflow_with_config(name, base_url, tmp_path):
    wf = json.loads((WORKFLOWS / name).read_text(encoding="utf-8"))
    for node in wf["nodes"]:
        if node["name"] == "SET – Config":
            for a in node["parameters"]["assignments"]["assignments"]:
                if a["name"] == "crm_base_url":
                    a["value"] = base_url
                if a["name"] == "n8n_secret":
                    a["value"] = "test-n8n-secret"
    out = tmp_path / name
    out.write_text(json.dumps(wf, ensure_ascii=False), encoding="utf-8")
    return out


def _run(name, base_url, tmp_path, env=None, expect_ok=True):
    path = _workflow_with_config(name, base_url, tmp_path)
    proc = subprocess.run(
        [NODE, str(SIM / "executor.js"), str(path), base_url, str(SIM / "mocks.js")],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        env={**os.environ, **(env or {})},
    )
    lines = [l for l in proc.stdout.splitlines() if l.startswith("{")]
    assert lines, f"no output from executor: {proc.stdout}\n{proc.stderr}"
    result = json.loads(lines[-1])
    assert result["ok"] is expect_ok, json.dumps(result, ensure_ascii=False, indent=1)
    return result


def test_crawler_analyzer_enricher_produce_enriched_leads(live_crm, tmp_path):
    app, base = live_crm
    from app.extensions import db
    from app.leads.models import Lead
    from app.listings.models import CrawlState, Listing, ListingMatch
    from app.search.models import SearchProfile
    from app.users.services import create_organization

    with app.app_context():
        org = create_organization("E2E Org", "e2e-org")
        db.session.flush()
        other = create_organization("Other Org", "other-org")
        db.session.flush()
        db.session.add_all(
            [
                SearchProfile(organization_id=org.id, name="Lukot Uusimaa", remonttityyppi="Lukkoremontti / kulunvalvonta",
                              regions=["Uusimaa"], source="oikotie", is_active=True, needs_rematch=False,
                              daily_lead_limit=0),
                SearchProfile(organization_id=other.id, name="Putket", remonttityyppi="Putkiremontti",
                              regions=["Uusimaa"], source="oikotie", is_active=True, needs_rematch=False),
            ]
        )
        db.session.commit()
        org_id, other_id = org.id, other.id

    # 1. Crawler: 18 incremental tasks + 2 full-pass slices.
    crawl = _run("flowleads-crawler.json", base, tmp_path)
    assert crawl["runs"]["HTTP – CRM Ingest"] >= 18
    with app.app_context():
        assert Listing.query.count() == 30
        assert Listing.query.filter_by(maakunta="Uusimaa").count() == 30
        assert {l.analysis_status for l in Listing.query.all()} == {"pending"}
        uusimaa = CrawlState.query.filter_by(maakunta="Uusimaa").one()
        assert uusimaa.last_incremental_at is not None
        assert uusimaa.last_error is None

    # Second crawl: nothing new -> incremental stops on page 1.
    _run("flowleads-crawler.json", base, tmp_path)
    with app.app_context():
        assert Listing.query.count() == 30

    # 2. Analyzer: claims in batches of 20 until the queue is empty.
    analysis = _run("flowleads-analyzer.json", base, tmp_path)
    assert analysis["runs"]["AI – Analyze Listing"] == 29  # 1004's detail page fails before AI
    with app.app_context():
        done = Listing.query.filter_by(analysis_status="done").count()
        assert done == 29
        failed = Listing.query.filter_by(external_id="1004").one()
        assert failed.analysis_status == "pending"  # retried on a later run
        assert "Detail page failed" in failed.analysis_error

        l1 = Listing.query.filter_by(external_id="1001").one()
        assert l1.taloyhtio == "As Oy Lukkotesti"
        # building data: from the Oikotie card (1001) or from the AI (1002)
        assert (l1.build_year, l1.building_type) == (1974, "Kerrostalo")
        l2b = Listing.query.filter_by(external_id="1002").one()
        assert (l2b.build_year, l2b.building_type) == (1988, "Rivitalo")
        assert l1.renovations[0].timing_year == 2027
        assert [r.remonttityyppi for r in l1.renovations] == ["Lukkoremontti / kulunvalvonta"]
        assert l1.contact_status == "none"  # contacts were on the page
        l2 = Listing.query.filter_by(external_id="1002").one()
        assert l2.contact_status == "pending"

        assert ListingMatch.query.count() == 2
        leads = Lead.query.filter_by(organization_id=org_id).order_by(Lead.source_ref).all()
        assert [l.source_ref for l in leads] == ["oikotie-1001", "oikotie-1002"]
        assert leads[0].company == "As Oy Lukkotesti"  # named after the taloyhtiö
        assert leads[0].title == "Isännöitsijä: Isännöinti Testi Oy"
        assert leads[0].phone == "040 123 4567"
        assert leads[0].email == "testi@isannointi.fi"
        assert not leads[1].phone
        # The pipe profile matches nothing (1003's pipe renovation is already done).
        assert Lead.query.filter_by(organization_id=other_id).count() == 0

    # 3. Enricher: finds contacts for 1002 and updates the lead.
    enrich = _run("flowleads-enricher.json", base, tmp_path)
    assert enrich["runs"]["HTTP – CRM Save Contacts"] == 1
    with app.app_context():
        l2 = Listing.query.filter_by(external_id="1002").one()
        assert l2.contact_status == "done"
        assert l2.contact_source == "finder"
        lead = Lead.query.filter_by(organization_id=org_id, source_ref="oikotie-1002").one()
        assert lead.phone == "040 999 8888"  # normalized (app/listings/normalize.py)
        assert lead.title == "Isännöitsijä: Avaimeton Isännöinti Oy"


def test_crawler_stops_the_whole_run_when_oikotie_blocks_it(live_crm, tmp_path):
    """A 403/captcha from Oikotie ends the run: one error is recorded and no
    further regions are requested (hammering on only prolongs the block)."""
    app, base = live_crm
    from app.listings.models import CrawlState, Listing

    crawl = _run("flowleads-crawler.json", base, tmp_path, env={"MOCK_OIKOTIE_BLOCKED": "1"})
    assert crawl["runs"]["HTTP – Fetch Oikotie Listings API"] == 1
    assert crawl["runs"]["HTTP – CRM Ingest"] == 1
    with app.app_context():
        assert Listing.query.count() == 0
        errors = [s.last_error for s in CrawlState.query.all() if s.last_error]
        assert len(errors) == 1
        assert "403" in errors[0]


def test_analyzer_analyses_imported_text_without_fetching_a_page(live_crm, tmp_path):
    """An imported listing has no Oikotie page: the Analyzer classifies the
    text it was imported with and the lead appears, with no detail-page request."""
    app, base = live_crm
    from app.extensions import db
    from app.leads.models import Lead
    from app.listings.import_services import import_listings
    from app.listings.models import Listing
    from app.search.models import SearchProfile
    from app.users.services import create_organization

    with app.app_context():
        org = create_organization("Import Org", "import-org")
        db.session.flush()
        db.session.add(
            SearchProfile(organization_id=org.id, name="Lukot", remonttityyppi="Lukkoremontti / kulunvalvonta",
                          regions=["Uusimaa"], source="oikotie", is_active=True, needs_rematch=False,
                          daily_lead_limit=0)
        )
        db.session.commit()
        org_id = org.id
        result = import_listings(
            [
                {
                    "taloyhtio": "As Oy Tuonti",
                    "osoite": "Tuontitie 1",
                    "kaupunki": "Espoo",
                    "maakunta": "Uusimaa",
                    "description": "Taloyhtiö As Oy Tuonti. Hallitus valmistelee lukituksen uusimista (iLOQ) vuodelle 2027.",
                }
            ]
        )
        assert result["queued"] == 1

    run = _run("flowleads-analyzer.json", base, tmp_path)
    assert run["runs"].get("HTTP – Fetch Listing Detail Page", 0) == 0
    assert run["runs"]["AI – Analyze Listing"] == 1
    with app.app_context():
        listing = Listing.query.one()
        assert listing.analysis_status == "done"
        assert [r.remonttityyppi for r in listing.renovations] == ["Lukkoremontti / kulunvalvonta"]
        lead = Lead.query.filter_by(organization_id=org_id).one()
        assert lead.source == "import"


def _pending_contact_listing(app):
    """An imported, typed listing that a profile matched and that has no contacts."""
    from app.extensions import db
    from app.listings.import_services import import_listings
    from app.listings.models import Listing
    from app.search.models import SearchProfile
    from app.users.services import create_organization

    with app.app_context():
        org = create_organization("Contacts Org", "contacts-org")
        db.session.flush()
        db.session.add(
            SearchProfile(organization_id=org.id, name="Lukot", remonttityyppi="Lukkoremontti / kulunvalvonta",
                          regions=["Uusimaa"], source="oikotie", is_active=True, needs_rematch=False,
                          daily_lead_limit=0)
        )
        db.session.commit()
        import_listings([{
            "taloyhtio": "As Oy Avaimeton", "osoite": "Lukkotie 2", "kaupunki": "Espoo", "maakunta": "Uusimaa",
            "remonttityyppi": "Lukkoremontti / kulunvalvonta", "isannoitsija": "Avaimeton Isännöinti Oy",
        }])
        listing = Listing.query.one()
        assert listing.contact_status == "pending"
        return listing.id


def test_enricher_uses_asiakastieto_when_finder_shows_a_bot_check(live_crm, tmp_path):
    """Finder answered n8n Cloud with an AWS WAF page (12/2026): that is not "no results",
    and Asiakastieto is still searched."""
    app, base = live_crm
    from app.extensions import db
    from app.listings.models import Listing

    listing_id = _pending_contact_listing(app)
    run = _run("flowleads-enricher.json", base, tmp_path, env={"MOCK_FINDER_BLOCKED": "1"})
    assert run["runs"].get("HTTP – Fetch Finder Company Page", 0) == 0
    assert run["runs"]["HTTP – Search Asiakastieto"] == 1
    with app.app_context():
        listing = db.session.get(Listing, listing_id)
        assert listing.contact_status == "done"
        assert listing.isannoitsija_puh


def test_enricher_stops_without_marking_listings_when_both_sources_block(live_crm, tmp_path):
    app, base = live_crm
    from app.extensions import db
    from app.listings.models import Listing

    listing_id = _pending_contact_listing(app)
    run = _run("flowleads-enricher.json", base, tmp_path, env={"MOCK_DIRECTORY_BLOCKED": "1"}, expect_ok=False)
    assert "bottisuojaus" in run["error"]
    with app.app_context():
        listing = db.session.get(Listing, listing_id)
        assert listing.contact_status != "not_found"  # handed out again after the claim timeout


def test_enricher_saves_nothing_when_the_ai_call_fails(live_crm, tmp_path):
    """12/2026 the Claude call answered "Bad request" and the old chain saved the phone number
    a regex had scraped from the directory page instead. Now: status failed, nothing saved."""
    app, base = live_crm
    from app.extensions import db
    from app.listings.models import Listing

    listing_id = _pending_contact_listing(app)
    _run("flowleads-enricher.json", base, tmp_path, env={"MOCK_AI_ERROR": "1"})
    with app.app_context():
        listing = db.session.get(Listing, listing_id)
        assert listing.contact_status == "pending"  # failed -> tried again later
        assert listing.contact_attempts == 1
        assert not listing.isannoitsija_puh and not listing.isannoitsija_website


def test_enricher_never_saves_the_directorys_own_phone_number(live_crm, tmp_path):
    app, base = live_crm
    from app.extensions import db
    from app.listings.models import Listing

    listing_id = _pending_contact_listing(app)
    _run("flowleads-enricher.json", base, tmp_path, env={"MOCK_AI_DIRECTORY_PHONE": "1"})
    with app.app_context():
        listing = db.session.get(Listing, listing_id)
        assert listing.contact_status == "not_found"
        assert not listing.isannoitsija_puh


def test_enricher_stops_when_finder_blocks_and_asiakastieto_is_not_rendered(live_crm, tmp_path):
    """Production 12/2026: Finder = AWS WAF, Asiakastieto search = Angular shell with
    {{ template }} links and the site's own phone numbers. Nothing may be saved."""
    app, base = live_crm
    from app.extensions import db
    from app.listings.models import Listing

    listing_id = _pending_contact_listing(app)
    run = _run("flowleads-enricher.json", base, tmp_path,
               env={"MOCK_FINDER_BLOCKED": "1", "MOCK_ASIAKASTIETO_SPA": "1"}, expect_ok=False)
    assert "bottisuojaus" in run["error"]
    with app.app_context():
        listing = db.session.get(Listing, listing_id)
        assert listing.contact_status == "processing"  # handed out again after the claim timeout
        assert not listing.isannoitsija_puh and not listing.isannoitsija_website
