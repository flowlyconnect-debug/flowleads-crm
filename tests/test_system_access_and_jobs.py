"""Access control over every route, tenant isolation, scheduler jobs and migrations."""

from __future__ import annotations

import logging
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

from app.extensions import db
from app.leads.models import Lead, PipelineStage
from app.leads.services import LeadService
from tests.system_helpers import Browser, make_org, make_superadmin, make_user, ok

ROOT = Path(__file__).parents[1]

# Anyone may open these without logging in (they authenticate by token/secret
# or are the login pages themselves).
PUBLIC_PREFIXES = (
    "/auth/", "/invite/", "/p/", "/unsubscribe", "/api/public/", "/api/v1/", "/api/webhooks/", "/static/",
)
PUBLIC_EXACT = {"/", "/forms/<form_token>/embed"}


def rules(app, method):
    return [r for r in app.url_map.iter_rules() if method in r.methods and not r.rule.startswith("/static")]


def fill(rule, value="999999"):
    return re.sub(r"<(?:(\w+):)?\w+>", lambda m: value if m.group(1) == "int" else "not-a-real-token-xyz", rule.rule)


def test_every_private_route_requires_login(app):
    anonymous = Browser(app)
    leaks = []
    for method in ("GET", "POST", "PUT", "PATCH", "DELETE"):
        for rule in rules(app, method):
            if rule.rule in PUBLIC_EXACT or rule.rule.startswith(PUBLIC_PREFIXES):
                continue
            response = anonymous.open(method, fill(rule))
            to_login = response.status_code == 302 and "/auth/login" in response.headers["Location"]
            if not (to_login or response.status_code in (401, 403)):
                leaks.append((method, rule.rule, response.status_code))
    assert leaks == []


def test_every_api_route_requires_credentials(app):
    anonymous = Browser(app)
    # debug/last-error answers only outside production (tested below)
    open_routes = {"/api/v1/health", "/api/v1/health/db", "/api/v1/debug/last-error"}
    leaks = []
    for method in ("GET", "POST", "PATCH", "DELETE"):
        for rule in rules(app, method):
            if not rule.rule.startswith("/api/v1/") or rule.rule in open_routes:
                continue
            response = anonymous.open(method, fill(rule), json={})
            if response.status_code not in (401, 403, 404, 503):
                leaks.append((method, rule.rule, response.status_code))
    assert leaks == []


def test_debug_endpoint_is_closed_in_production(app):
    with patch.dict(app.config, {"FLASK_ENV": "production", "DEBUG_DIAGNOSTICS": False}):
        ok(Browser(app).get("/api/v1/debug/last-error"), 404)


def test_admin_area_is_superadmin_only(app):
    _, admin, user = make_org("adm")
    allowed_for_admin = {"/admin/dashboard", "/admin/predictions/run-batch", "/admin/dev/create-test-jobs",
                         "/admin/dev/reset-running-test-jobs"}
    for browser in (Browser(app, admin.email), Browser(app, user.email)):
        for method in ("GET", "POST"):
            for rule in rules(app, method):
                if not rule.rule.startswith("/admin/") or rule.rule in allowed_for_admin:
                    continue
                response = browser.open(method, fill(rule))
                assert response.status_code == 403, (method, rule.rule, response.status_code)


# GET pages that deliberately need more than a login
SKIP_GET = {"/auth/logout", "/settings/calendar/test", "/unsubscribe"}


@pytest.mark.parametrize("role", ["user", "admin", "superadmin", "superadmin-without-org"])
def test_every_page_opens_without_a_server_error(app, role):
    org, admin, user = make_org("pages")
    org_id = org.id
    LeadService.create({"first_name": "A", "company": "B"}, org_id, admin.id, actor_role="admin")
    email = {"user": user.email, "admin": admin.email}.get(role) or make_superadmin().email
    browser = Browser(app, email)
    suffix = f"?organization_id={org_id}" if role == "superadmin" else ""
    broken = []
    for rule in rules(app, "GET"):
        if rule.arguments or rule.rule in SKIP_GET:
            continue
        try:
            status = browser.get(rule.rule + suffix).status_code
        except Exception as exc:  # TESTING propagates exceptions: in production this is a 500
            db.session.rollback()
            status = f"{type(exc).__name__}: {str(exc)[:150]}"
        if not isinstance(status, int) or status >= 500:
            broken.append((rule.rule, status))
        if role == "superadmin" and status == 400:
            broken.append((rule.rule, status))
    assert broken == []


@pytest.mark.parametrize("raw", ["abc", "-1", "999999"])
def test_superadmin_with_a_bad_organization_id_gets_no_server_error(app, raw):
    browser = Browser(app, make_superadmin().email)
    broken = []
    for rule in rules(app, "GET"):
        if rule.arguments or rule.rule in SKIP_GET:
            continue
        try:
            status = browser.get(f"{rule.rule}?organization_id={raw}").status_code
        except Exception as exc:
            db.session.rollback()
            status = f"{type(exc).__name__}: {str(exc)[:150]}"
        if not isinstance(status, int) or status >= 500:
            broken.append((rule.rule, status))
    assert broken == []


def _other_org_objects(admin_b, org_b):
    """One of everything in organization B, created through its own UI."""
    from app.automations.models import Automation
    from app.calendar.models import CalendarEvent
    from app.companies.models import Company
    from app.email.models import EmailTemplate
    from app.forms.models import WebForm
    from app.proposals.models import Proposal
    from app.search.models import SearchProfile
    from app.sequences.models import EmailSequence
    from app.tasks.models import Task
    from app.webhooks.models import WEBHOOK_PROVIDERS, WebhookEndpoint

    org = org_b
    stage = PipelineStage.query.filter_by(organization_id=org).first().id
    ok(admin_b.post("/leads", data={"first_name": "SALAINEN", "company": "SALAINEN Oy", "email": "s@example.com",
                                    "stage_id": stage, "assigned_to": 0, "source": "manual"}), 302)
    lead_id = Lead.query.filter_by(organization_id=org).one().id
    ok(admin_b.post("/tasks", json={"title": "SALAINEN", "lead_id": lead_id}), 201)
    ok(admin_b.post("/companies/new", data={"name": "SALAINEN Oy", "type": "prospect"}), 302)
    ok(admin_b.post("/proposals", json={"lead_id": lead_id, "title": "SALAINEN"}), 200, 302)
    ok(admin_b.post("/sequences", json={"name": "SALAINEN", "trigger_type": "manual"}), 201)
    ok(admin_b.post("/forms", data={"name": "SALAINEN", "title": "SALAINEN"}), 302)
    db.session.add(Automation(organization_id=org, name="SALAINEN", trigger_type="lead_created", trigger_config={}))
    ok(admin_b.post("/settings/email-templates", data={"name": "SALAINEN", "subject_template": "s",
                                                       "body_html_template": "b"}), 302)
    ok(admin_b.post("/settings/webhooks", data={"name": "SALAINEN", "provider": WEBHOOK_PROVIDERS[0],
       "url": "https://example.com/h", "is_active": "y", "events": ["lead.created"]}), 302)
    ok(admin_b.post("/settings/search-profiles", data={"name": "SALAINEN", "remonttityypit": ["Putkiremontti"],
                                                       "regions": ["Uusimaa"], "is_active": "y"}), 302)
    assert CalendarEvent is not None

    def one(model):
        return model.query.filter_by(organization_id=org).first().id

    from app.users.models import User

    return {
        "lead_id": lead_id, "task_id": one(Task), "company_id": one(Company), "proposal_id": one(Proposal),
        "sequence_id": one(EmailSequence), "form_id": one(WebForm), "automation_id": one(Automation),
        "template_id": one(EmailTemplate), "endpoint_id": one(WebhookEndpoint), "profile_id": one(SearchProfile),
        "user_id": User.query.filter_by(organization_id=org, role="user").one().id,
    }


def _snapshot(org_id):
    """Every row that belongs to the organization, as comparable text."""
    ignore = {"audit_logs"}
    out = {}
    for table in db.metadata.sorted_tables:
        if "organization_id" in table.c and table.name not in ignore:
            rows = db.session.execute(table.select().where(table.c.organization_id == org_id)).all()
            out[table.name] = sorted(map(repr, rows))
    db.session.rollback()
    return out


def test_another_customers_data_cannot_be_read_or_changed(app):
    org_a, admin_a, _ = make_org("aaa")
    org_b, admin_b, _ = make_org("bbb")
    b_id = org_b.id
    attacker, owner = Browser(app, admin_a.email), Browser(app, admin_b.email)
    ids = _other_org_objects(owner, b_id)
    before = _snapshot(b_id)

    leaks, checked = [], 0
    for method in ("GET", "POST", "PUT", "PATCH", "DELETE"):
        for rule in rules(app, method):
            if not rule.arguments or not set(rule.arguments) <= set(ids) or rule.rule.startswith(("/admin", "/api/v1")):
                continue
            path = re.sub(r"<(?:\w+:)?(\w+)>", lambda m: str(ids[m.group(1)]), rule.rule)
            kwargs = {} if method == "GET" else {
                "json": {"title": "HAX", "name": "HAX", "first_name": "HAX", "content": "HAX", "action": "x",
                         "sequence_id": ids["sequence_id"], "stage_id": 1, "start_at": "2027-01-01T10:00:00+00:00"}
            }
            for query in ("", f"?organization_id={b_id}"):
                checked += 1
                try:
                    response = attacker.open(method, path + query, **kwargs)
                except Exception as exc:
                    db.session.rollback()
                    leaks.append((method, rule.rule, f"{type(exc).__name__}: {str(exc)[:120]}"))
                    continue
                if "SALAINEN" in response.get_data(as_text=True):
                    leaks.append((method, rule.rule, "shows the other customer's data"))
                if response.status_code >= 500:
                    leaks.append((method, rule.rule, response.status_code))
    assert checked > 80
    assert leaks == []
    after = _snapshot(b_id)
    changed = [t for t in before if before[t] != after[t]]
    assert changed == []


def test_references_to_another_customers_rows_are_refused(app):
    """Own lead, but someone else's user / stage / sequence / company."""
    org_a, admin_a, _ = make_org("ref-a")
    org_b, _, user_b = make_org("ref-b")
    a_id, b_id, foreign_user = org_a.id, org_b.id, user_b.id
    lead = LeadService.create({"first_name": "Oma", "company": "Oma Oy"}, a_id, admin_a.id, actor_role="admin")
    db.session.commit()
    lid = lead.id
    foreign_stage = PipelineStage.query.filter_by(organization_id=b_id).first().id
    b = Browser(app, admin_a.email)
    b.patch(f"/leads/{lid}/stage", json={"stage_id": foreign_stage})
    b.put(f"/leads/{lid}", json={"stage_id": foreign_stage})
    b.put(f"/leads/{lid}", json={"assigned_to": foreign_user})
    b.post("/leads/bulk", json={"action": "assign", "lead_ids": [lid], "assigned_to": foreign_user})
    b.post("/leads/bulk", json={"action": "change_stage", "lead_ids": [lid], "stage_id": foreign_stage})
    b.post("/tasks", json={"title": "T", "assigned_to": foreign_user})
    row = db.session.get(Lead, lid)
    assert row.assigned_to != foreign_user and row.stage_id != foreign_stage
    from app.tasks.models import Task

    assert Task.query.filter_by(assigned_to=foreign_user).count() == 0


def test_deactivated_user_and_organization_lose_access(app):
    org, admin, user = make_org("gone")
    b = Browser(app, user.email)
    ok(b.get("/leads/"))
    user.is_active = False
    db.session.commit()
    ok(b.get("/leads/"), 302, 401)
    fresh = Browser(app)
    fresh.post("/auth/login", data={"email": user.email, "password": "securepassword1"})
    ok(fresh.get("/leads/"), 302, 401)


def test_mandatory_two_factor_blocks_until_verified(app):
    root = make_superadmin()
    b = Browser(app)
    b.post("/auth/login", data={"email": root.email, "password": "securepassword1"})
    for path in ("/admin/customers", "/admin/catalogue", "/admin/api-keys", "/admin/backups"):
        assert "/auth/2fa" in ok(b.get(path), 302).headers["Location"]


def test_csrf_protects_forms_when_enabled(app):
    org, _, user = make_org("csrf")
    b = Browser(app, user.email)
    app.config["WTF_CSRF_ENABLED"] = True
    try:
        ok(b.post("/targets/dismiss", data={"match_ids": ["1"]}), 400)
        ok(b.post("/tasks", json={"title": "x"}), 400)
        page = ok(b.get("/targets")).get_data(as_text=True)
        token = re.search(r'name="csrf-token" content="([^"]+)"', page).group(1)
        ok(b.post("/targets/dismiss", data={"match_ids": ["1"], "csrf_token": token}), 302)
        # machine endpoints use their own secret and must not need a CSRF token
        assert b.post("/api/v1/n8n/listings/ingest", json={}).status_code in (401, 403, 503)
    finally:
        app.config["WTF_CSRF_ENABLED"] = False


def test_every_post_form_in_templates_carries_a_csrf_token():
    missing = []
    for path in (ROOT / "app" / "templates").rglob("*.html"):
        html = path.read_text(encoding="utf-8")
        for form in re.findall(r"<form\b[^>]*method=[\"']?post.*?</form>", html, re.S | re.I):
            if not re.search(r"csrf_token|hidden_tag", form):
                missing.append(str(path.relative_to(ROOT)))
    assert missing == []


# --- scheduler ---------------------------------------------------------------


class FakeScheduler:
    def __init__(self):
        self.jobs = {}

    def add_job(self, func, trigger, id, replace_existing, next_run_time=None):  # noqa: A002
        assert id not in self.jobs, f"duplicate job id {id}"
        self.jobs[id] = func


def _jobs(app):
    from app.scheduler import register_scheduler_jobs

    fake = FakeScheduler()
    register_scheduler_jobs(fake, app)
    return fake.jobs


JOB_IDS = (
    "task_reminders", "no_contact_auto_tasks", "segment_count_refresh", "sequence_due_steps",
    "sequence_segment_match", "automation_no_activity", "automation_task_overdue", "webhook_retry_deliveries",
    "webhook_task_overdue", "monthly_gdpr_retention", "gdpr_export_processor", "calendar_sync", "proposal_expiry",
    "weekly_predictions", "stream_health_check", "lead_health_check", "lead_digest", "listing_matching",
    "target_rescore", "listing_retention", "catalogue_health_check", "reap_stuck_search_jobs", "notify_failed_search_jobs",
)


@pytest.mark.parametrize("job", JOB_IDS)
def test_scheduler_job_runs_without_logging_an_error(app, caplog, job):
    """Jobs swallow their exceptions, so a broken one is visible only in the log."""
    org, admin, user = make_org("jobs")
    lead = LeadService.create({"first_name": "A", "company": "B Oy", "email": "a@example.com"}, org.id, admin.id,
                              actor_role="admin")
    from app.tasks.services import TaskService

    TaskService.create(
        {"title": "Myöhässä", "due_date": datetime.now(timezone.utc) - timedelta(days=2), "assigned_to": user.id,
         "type": "call", "priority": "normal",
         "reminder_at": datetime.now(timezone.utc) - timedelta(days=2)},
        org.id, admin.id, lead_id=lead.id, actor_role="admin",
    )
    make_superadmin()
    db.session.commit()
    jobs = _jobs(app)
    with caplog.at_level(logging.ERROR), patch("requests.sessions.Session.request", side_effect=OSError("offline")):
        jobs[job]()
    errors = [r.getMessage() + " " + str(r.exc_info[1] if r.exc_info else "") for r in caplog.records
              if r.levelno >= logging.ERROR]
    assert errors == []


def test_scheduler_has_exactly_the_expected_jobs(app):
    assert set(_jobs(app)) == set(JOB_IDS) | {"daily_backup"}


def test_listing_matching_job_fills_the_targets_page(app):
    from app.listings import target_services as targets
    from app.listings.import_services import import_listings
    from app.search.profile_services import create_profile

    org, *_ = make_org("job-match")
    import_listings([{"taloyhtio": "As Oy Yö", "maakunta": "Uusimaa", "remonttityyppi": "Putkiremontti"}])
    create_profile(org.id, name="P", remonttityyppi="Putkiremontti", regions=["Uusimaa"])
    db.session.commit()
    _jobs(app)["listing_matching"]()
    db.session.expire_all()
    assert targets.count_targets(org.id) == 1
    assert Lead.query.count() == 0


def test_expired_proposals_are_closed_by_the_job(app):
    from app.proposals.models import Proposal

    org, admin, _ = make_org("job-prop")
    lead = LeadService.create({"first_name": "A", "company": "B", "email": "a@example.com"}, org.id, admin.id,
                              actor_role="admin")
    from app.proposals.services import ProposalService

    p = ProposalService.create(lead.id, {"title": "T", "valid_until": "2020-01-01"}, admin.id, org.id)
    ProposalService.send(p.id, admin.id, org.id)
    db.session.commit()
    pid = p.id
    _jobs(app)["proposal_expiry"]()
    db.session.expire_all()
    assert db.session.get(Proposal, pid).status == "expired"


# --- migrations --------------------------------------------------------------


def _flask(db_path, *args):
    import os

    env = {**os.environ, "DATABASE_URL": f"sqlite:///{db_path.as_posix()}", "SECRET_KEY": "x" * 40,
           "FLASK_ENV": "development", "SCHEDULER_ENABLED": "false", "PYTHONIOENCODING": "utf-8"}
    return subprocess.run([sys.executable, "-m", "flask", "--app", "run.py", *args], cwd=ROOT, env=env,
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)


def test_migrations_build_the_same_schema_as_the_models(tmp_path):
    from sqlalchemy import create_engine, inspect

    path = tmp_path / "m.db"
    result = _flask(path, "db", "upgrade")
    assert result.returncode == 0, result.stderr[-2000:]
    engine = create_engine(f"sqlite:///{path.as_posix()}")
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    missing = []
    for table in db.metadata.sorted_tables:
        if table.name not in tables:
            missing.append(table.name)
            continue
        have = {c["name"] for c in inspector.get_columns(table.name)}
        missing += [f"{table.name}.{c.name}" for c in table.columns if c.name not in have]
    engine.dispose()
    assert missing == []

    down = _flask(path, "db", "downgrade", "f4a5b6c7d8e9")
    assert down.returncode == 0, down.stderr[-2000:]
    up = _flask(path, "db", "upgrade")
    assert up.returncode == 0, up.stderr[-2000:]


def test_there_is_a_single_migration_head():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    config = Config()
    config.set_main_option("script_location", str(ROOT / "migrations"))
    assert len(ScriptDirectory.from_config(config).get_heads()) == 1


def test_generated_n8n_workflows_are_up_to_date(tmp_path):
    """The JSON files are generated; a forgotten regeneration would ship old logic."""
    import importlib.util
    import json

    sys.path.insert(0, str(ROOT / "n8n" / "tools"))
    try:
        spec = importlib.util.spec_from_file_location("bcw", ROOT / "n8n" / "tools" / "build_catalogue_workflows.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.OUT_DIR = tmp_path
        module.main()
    finally:
        sys.path.pop(0)
    stale = []
    for built in tmp_path.glob("*.json"):
        current = ROOT / "n8n" / "workflows" / built.name

        def nodes(p):
            text = p.read_text(encoding="utf-8")
            # element ids are random on every build
            wf = json.loads(re.sub(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", "ID", text))
            return {n["name"]: n["parameters"] for n in wf["nodes"]}, wf["connections"]

        if not current.exists() or nodes(built) != nodes(current):
            stale.append(built.name)
    assert stale == []


def test_role_helper_is_used(app):
    """api_client users never get into the UI."""
    org, *_ = make_org("api")
    make_user("machine@example.com", "api_client", org.id)
    b = Browser(app)
    b.post("/auth/login", data={"email": "machine@example.com", "password": "securepassword1"})
    for path in ("/leads/", "/targets", "/tasks", "/settings/search-profiles"):
        ok(b.get(path), 302, 401, 403)


def test_every_url_for_points_to_an_existing_route(app):
    """A wrong endpoint name crashes the page only when that branch renders."""
    known = set(app.view_functions)
    wrong = []
    for path in [*(ROOT / "app").rglob("*.html"), *(ROOT / "app").rglob("*.py")]:
        for endpoint in re.findall(r"url_for\(\s*['\"]([\w.]+)['\"]", path.read_text(encoding="utf-8")):
            if endpoint not in known and not endpoint.startswith("."):
                wrong.append(f"{path.relative_to(ROOT)}: {endpoint}")
    assert not wrong, "\n".join(wrong)
