"""Flask CLI commands."""

import sys

import click
from flask import current_app
from flask.cli import with_appcontext

from app.core.security import normalize_email, validate_email, validate_password
from app.extensions import db


def register_cli(app):
    @app.cli.command("create-superadmin")
    @click.option("--email", default=None, help="Superadmin email")
    @click.option("--password", default=None, help="Superadmin password", hide_input=True)
    def create_superadmin(email, password):
        """Create a superadmin user (prompts if options omitted)."""
        if not email:
            email = click.prompt("Email")
        if not password:
            password = click.prompt("Password", hide_input=True, confirmation_prompt=True)

        normalized = normalize_email(email)
        if not normalized or not validate_email(normalized):
            click.echo("Invalid email address.", err=True)
            sys.exit(1)

        ok, msg = validate_password(password)
        if not ok:
            click.echo(msg, err=True)
            sys.exit(1)

        from app.users.services import create_user, get_user_by_email

        if get_user_by_email(normalized):
            click.echo("Email is already registered.", err=True)
            sys.exit(1)

        user = create_user(normalized, password, role="superadmin", organization_id=None)
        db.session.commit()
        click.echo(f"Superadmin created: {user.email}")
        click.echo("Complete 2FA setup on first login.")

    @app.cli.command("create-organization")
    @click.option("--name", default=None, help="Organization display name")
    @click.option("--slug", default=None, help="URL-safe slug (lowercase, hyphens)")
    @with_appcontext
    def create_organization_cmd(name, slug):
        """Create an organization (seeds default pipeline stages and automations)."""
        if not name:
            name = click.prompt("Organization name")
        if not slug:
            slug = click.prompt("Slug (e.g. acme-corp)")

        from app.users.services import UserServiceError, create_organization

        try:
            org = create_organization(name, slug)
            db.session.commit()
        except UserServiceError as exc:
            db.session.rollback()
            click.echo(exc.message, err=True)
            sys.exit(1)

        click.echo(f"Organization created: {org.name} (id={org.id}, slug={org.slug})")

    @app.cli.command("backup-create")
    @with_appcontext
    def backup_create():
        """Create a backup archive now."""
        from app.backups.services import BackupServiceError, create_backup

        try:
            filename = create_backup(triggered_by_user_id=None)
            click.echo(f"Backup created: {filename}")
        except BackupServiceError as exc:
            click.echo(exc.message, err=True)
            sys.exit(1)

    @app.cli.command("backup-restore")
    @click.argument("filename")
    @click.option("--email", default=None, help="Superadmin email")
    @click.option("--yes", is_flag=True, help="Skip confirmation prompt")
    @with_appcontext
    def backup_restore(filename, email, yes):
        """Restore from a backup file (superadmin + password + 2FA)."""
        from app.backups.services import BackupServiceError, restore_backup
        from app.users.models import User
        from app.users.services import get_user_by_email

        if not yes:
            click.confirm(
                "This will OVERWRITE current data. Continue?",
                abort=True,
            )

        if not email:
            email = click.prompt("Superadmin email")
        normalized = normalize_email(email)
        user = get_user_by_email(normalized) if normalized else None
        if not user or not user.is_superadmin():
            click.echo("Superadmin user required.", err=True)
            sys.exit(1)

        password = click.prompt("Password", hide_input=True)
        totp_code = click.prompt("2FA code")

        try:
            restore_backup(
                filename,
                confirmed_by_user_id=user.id,
                totp_code=totp_code,
                password=password,
            )
            click.echo("Restore completed.")
        except BackupServiceError as exc:
            click.echo(exc.message, err=True)
            sys.exit(1)

    @app.cli.command("rotate-api-key")
    @click.argument("key_id", type=int)
    @with_appcontext
    def rotate_api_key_cmd(key_id):
        """Revoke an API key and create a replacement with the same org/name."""
        from app.api.services import APIKeyServiceError, rotate_api_key

        try:
            _api_key, full_key = rotate_api_key(key_id)
            db.session.commit()
            click.echo("API key rotated. New key (shown once):")
            click.echo(full_key)
        except APIKeyServiceError as exc:
            db.session.rollback()
            click.echo(exc.message, err=True)
            sys.exit(1)

    @app.cli.command("system-check")
    def system_check_command():
        """Email, backup, key and migration status (values are never printed)."""
        from app.admin.system_check import run_checks, summary

        marks = {"ok": "OK  ", "warn": "VAROITUS", "fail": "VIRHE", "info": "info"}
        checks = run_checks()
        group = None
        for check in checks:
            if check["group"] != group:
                group = check["group"]
                click.echo(f"\n{group}")
            click.echo(f"  [{marks[check['status']]}] {check['name']}: {check['detail']}")
        counts = summary(checks)
        click.echo(f"\n{counts['fail']} virhettä, {counts['warn']} varoitusta.")
        if counts["fail"]:
            raise SystemExit(1)

    @app.cli.command("smoke-check")
    def smoke_check_command():
        """Read-only check of the new code paths right after a deploy (app/admin/smoke.py)."""
        from app.admin.smoke import run_smoke

        results = run_smoke()
        for item in results:
            click.echo(f"  [{'OK  ' if item['ok'] else 'VIRHE'}] {item['name']}: {item['detail']}")
        failed = sum(1 for item in results if not item["ok"])
        click.echo(f"\n{failed} virhettä.")
        if failed:
            raise SystemExit(1)

    @app.cli.command("send-test-email")
    @click.argument("email")
    @with_appcontext
    def send_test_email_cmd(email):
        """Send a test email via Mailgun to the given address."""
        from app.core.security import normalize_email, validate_email
        from app.email.services import EmailServiceError, send_test_email_to_address

        normalized = normalize_email(email)
        if not normalized or not validate_email(normalized):
            click.echo("Invalid email address.", err=True)
            sys.exit(1)

        try:
            result = send_test_email_to_address(normalized)
            if result.get("success"):
                click.echo("Test email sent successfully.")
            else:
                click.echo(f"Failed: {result.get('error', 'unknown')}", err=True)
                sys.exit(1)
        except EmailServiceError as exc:
            click.echo(exc.message, err=True)
            sys.exit(1)

    @app.cli.command("purge-leads")
    @click.option("--with-listings", is_flag=True, help="Also delete the whole listing catalogue and its matches.")
    @click.option("--yes", is_flag=True, help="Actually delete. Without it only the counts are shown.")
    @with_appcontext
    def purge_leads_cmd(with_listings, yes):
        """Permanently delete ALL leads of ALL organizations (dry run by default)."""
        from app.core.audit import log_audit
        from app.leads.purge import purge_all_leads

        try:
            counts = purge_all_leads(with_listings=with_listings, dry_run=not yes)
            if yes:
                log_audit("leads_purged", target_type="lead", metadata={"with_listings": with_listings, "rows": counts})
                db.session.commit()
        except Exception:
            db.session.rollback()
            raise

        click.echo("Poistettu:" if yes else "Kuiva-ajo, mitään ei poistettu. Poistettaisiin:")
        for name, n in sorted(counts.items()):
            click.echo(f"  {name}: {n}")
        if not counts:
            click.echo("  (ei rivejä)")
        if not yes:
            click.echo("Aja uudelleen valitsimella --yes poistaaksesi pysyvästi.")

    @app.cli.command("purge-organizations")
    @click.option("--org", "org_ids", type=int, multiple=True, help="Organization id (repeatable).")
    @click.option("--all-customers", is_flag=True, help="Every organization without a superadmin.")
    @click.option("--yes", is_flag=True, help="Actually delete. Without it only the counts are shown.")
    @with_appcontext
    def purge_organizations_cmd(org_ids, all_customers, yes):
        """Permanently delete customer organizations with all their data (dry run by default)."""
        from app.admin.org_purge import OrganizationPurgeError, customer_organization_ids, purge_organization
        from app.core.audit import log_audit
        from app.users.models import Organization

        ids = customer_organization_ids() if all_customers else list(org_ids)
        if not ids:
            click.echo("Anna --org ID tai --all-customers.")
            return
        for org_id in ids:
            org = db.session.get(Organization, org_id)
            name = org.name if org else f"#{org_id}"
            try:
                counts = purge_organization(org_id, dry_run=not yes)
                if yes:
                    log_audit(
                        "organization_deleted",
                        target_type="organization",
                        target_id=org_id,
                        metadata={"name": name, "rows": counts},
                    )
                    db.session.commit()
            except OrganizationPurgeError as exc:
                db.session.rollback()
                click.echo(f"{name}: {exc.message}", err=True)
                continue
            click.echo(f"{name} ({'poistettu' if yes else 'kuiva-ajo, poistettaisiin'}):")
            for table, n in sorted(counts.items()):
                click.echo(f"  {table}: {n}")
        if not yes:
            click.echo("Aja uudelleen valitsimella --yes poistaaksesi pysyvästi.")

    @app.cli.command("cleanup-data")
    @click.option("--yes", is_flag=True, help="Actually clean up. Without it only the counts are shown.")
    @with_appcontext
    def cleanup_data_cmd(yes):
        """Remove stale data; never touches leads or their targets (dry run by default)."""
        from app.admin.data_cleanup import cleanup_stale_data
        from app.core.audit import log_audit

        try:
            counts = cleanup_stale_data(dry_run=not yes)
            if yes:
                log_audit("stale_data_cleaned", target_type="system", metadata={"rows": counts})
                db.session.commit()
        except Exception:
            db.session.rollback()
            raise

        click.echo("Siivottu:" if yes else "Kuiva-ajo, mitään ei muutettu. Siivottaisiin:")
        for what, n in counts.items():
            click.echo(f"  {what}: {n}")
        if not counts:
            click.echo("  (ei mitään siivottavaa)")
        if not yes:
            click.echo("Aja uudelleen valitsimella --yes siivotaksesi.")

    @app.cli.command("name-listings")
    @click.option("--source", "sources", multiple=True, help="Only this source, e.g. import or lupapiste (repeatable).")
    @click.option("--dry-run", is_flag=True, help="Show what would be named, change nothing.")
    @with_appcontext
    def name_listings_cmd(sources, dry_run):
        """Name address-only catalogue targets from the register (app/listings/naming.py)."""
        from app.listings.naming import name_unnamed_listings

        result = name_unnamed_listings(sources=list(sources) or None, dry_run=dry_run, log=click.echo)
        click.echo(f"Nimettömiä aktiivisia kohteita {result['checked']}, nimettävissä {result['named']}.")
        for example in result["examples"]:
            click.echo(f"  {example}")
        if dry_run:
            click.echo("Kuiva-ajo, mitään ei muutettu.")

    @app.cli.command("import-permits")
    @click.option("--kunta", "municipalities", multiple=True, help="Kuntanumero, e.g. 091 (repeatable). Default: all.")
    @click.option("--dry-run", is_flag=True, help="Fetch and show the rows, import nothing.")
    @with_appcontext
    def import_permits_cmd(municipalities, dry_run):
        """Import renovation permits from Lupapiste bulletins into the catalogue."""
        from app.listings.permit_feed import PermitFeedError, run_permit_feed

        try:
            result = run_permit_feed(municipalities=list(municipalities) or None, dry_run=dry_run, log=click.echo)
        except PermitFeedError as exc:
            click.echo(f"Virhe: {exc}")
            sys.exit(1)
        s = result["stats"]
        click.echo(
            f"Syötteitä {s['feeds']}, kuulutuksia {s['bulletins']}, remonttikuulutuksia {s['candidates']}, "
            f"uusia {s['new']}, taloyhtiökohteita {s['rows']} (taloyhtiön nimi {s['named']}), virheitä {s['errors']}."
        )
        if dry_run:
            for row in result["rows"] or []:
                types = ", ".join(r["remonttityyppi"] for r in row["renovations"]) or "Analyzerille"
                click.echo(f"  {row['kaupunki']}: {row['taloyhtio'] or row['osoite']} - {types}")
            click.echo("Kuiva-ajo, mitään ei tuotu.")
        elif result["import"]:
            i = result["import"]
            click.echo(
                f"Tuotu: uusia {i['created']}, päivitetty {i['updated']}, analysoitu {i['analysed']}, "
                f"Analyzerille {i['queued']}, osumia {i['matches']}, virheitä {len(i['errors'])}."
            )
        if not dry_run:
            click.echo(f"Aiempia nimettömiä lupakohteita nimetty: {result['renamed']}.")

    @app.cli.command("registry-sync")
    @click.option(
        "--step",
        "steps",
        multiple=True,
        type=click.Choice(["buildings", "permits", "addresses", "prh", "link", "resolve", "signals", "outlook", "publish"]),
        help="Aja vain nämä vaiheet (oletus: kaikki).",
    )
    @with_appcontext
    def registry_sync_cmd(steps):
        """Hae Ryhdin ja PRH:n avoin data ja laske signaalit (ei näy asiakkaille)."""
        from app.registry.services import STEPS, run_registry_sync

        result = run_registry_sync(steps=tuple(steps) or STEPS)
        for key, value in result.items():
            click.echo(f"{key}: {value}")

    @app.cli.command("run-scheduler")
    @with_appcontext
    def run_scheduler_cmd():
        """Run APScheduler for scheduled backups (blocking)."""
        from app.backups.scheduler import run_scheduler

        click.echo("Starting scheduler (backups, reminders every 15m, auto-tasks)...")
        run_scheduler(current_app._get_current_object())

    @app.cli.command("debug-lead-routes")
    @with_appcontext
    def debug_lead_routes():
        """Print registered lead/stage routes (debug 404 on stage PATCH)."""
        for rule in sorted(current_app.url_map.iter_rules(), key=lambda r: r.rule):
            rule_l = rule.rule.lower()
            if "lead" in rule_l or "stage" in rule_l:
                methods = ", ".join(sorted(m for m in rule.methods if m not in {"HEAD", "OPTIONS"}))
                click.echo(f"{methods:12} {rule.rule}")

    @app.cli.command("list-streams")
    @click.argument("org_slug")
    @with_appcontext
    def list_streams(org_slug):
        """List all lead streams for an organization."""
        from app.leads.models import LeadStream
        from app.users.models import Organization

        org = Organization.query.filter_by(slug=org_slug).first()
        if not org:
            click.echo("Organization not found.", err=True)
            sys.exit(1)
        streams = LeadStream.query.filter_by(organization_id=org.id).all()
        for stream in streams:
            status = "✓" if stream.is_active else "✗"
            click.echo(
                f"{status} [{stream.priority}] {stream.name} — "
                f"source:{stream.source_match} key:{stream.segment_key} leads:{stream.lead_count}"
            )
