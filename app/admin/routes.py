
from flask import Blueprint, abort, current_app, jsonify, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from app.core.urls import external_url
from app.admin.constants import FEATURE_CATALOG
from app.admin.invite_services import InviteServiceError, activate_source, create_invite, renew_invite
from app.admin.onboarding_services import CustomerOnboardingError, create_customer
from app.admin.services import list_customers_summary
from app.core.permissions import require_2fa, require_role
from app.extensions import db
from app.search.constants import FINNISH_REGIONS, REMONTTITYYPIT
from app.search.profile_services import form_regions
from app.search.models import SearchProfile
from app.users.services import UserServiceError, create_organization

admin_bp = Blueprint("admin", __name__, url_prefix="/admin")


# Secrets shown once (new API key, temporary password, invite link) wait on
# the server, not in the readable session cookie: app/core/one_time_secrets.py


def _store_onboarding_result(result: dict) -> None:
    from app.core import one_time_secrets

    one_time_secrets.remember("onboarding_result", result, current_user.id)


def _consume_onboarding_result() -> dict | None:
    from app.core import one_time_secrets

    return one_time_secrets.consume("onboarding_result", current_user.id)


@admin_bp.route("/dashboard")
@login_required
@require_role("superadmin", "admin")
@require_2fa
def dashboard():
    """The old "Hallintapaneeli" (two counts and the AI usage) is part of
    Järjestelmäraportit now; a customer admin lands on their own settings."""
    if current_user.is_superadmin():
        return redirect(url_for("analytics.admin_reports"))
    return redirect(url_for("settings.team_members"))


@admin_bp.route("/customers")
@login_required
@require_role("superadmin")
@require_2fa
def customers_list():
    from app.billing.plans import PLANS
    from app.billing.services import subscription_state

    customers = list_customers_summary()
    for row in customers:
        row["subscription"] = subscription_state(row["org"])
    return render_template(
        "admin/customers.html", customers=customers, feature_catalog=FEATURE_CATALOG, plans=PLANS
    )


@admin_bp.route("/customers/<int:organization_id>/targets-access", methods=["POST"])
@login_required
@require_role("superadmin")
@require_2fa
def set_customer_targets_route(organization_id: int):
    """Switch a customer's access to its targets off or back on. Off: it
    still sees how many targets it has, but cannot open or move them. Leads
    it already has stay."""
    from app.core.audit import log_audit
    from app.users.models import Organization

    organization = db.session.get(Organization, organization_id)
    if organization is None:
        abort(404)
    organization.targets_enabled = request.form.get("enabled") == "1"
    log_audit(
        "customer_targets_access_changed",
        user_id=current_user.id,
        organization_id=organization.id,
        target_type="organization",
        target_id=organization.id,
        metadata={"enabled": organization.targets_enabled},
    )
    db.session.commit()
    flash(
        f"{organization.name}: kohteet ovat käytössä."
        if organization.targets_enabled
        else f"{organization.name}: kohteiden käyttö on pois päältä. Asiakas näkee kohteiden määrän ja liidinsä.",
        "success",
    )
    return redirect(url_for("admin.customers_list"))


@admin_bp.route("/customers/<int:organization_id>/export-limit", methods=["POST"])
@login_required
@require_role("superadmin")
@require_2fa
def set_customer_export_limit_route(organization_id: int):
    """Lead rows the customer may export a day (app/core/export_limits.py);
    empty = the default (EXPORT_DAILY_ROWS), 0 = no limit."""
    from app.core.audit import log_audit
    from app.users.models import Organization

    organization = db.session.get(Organization, organization_id)
    if organization is None:
        abort(404)
    raw = (request.form.get("export_limit") or "").strip()
    try:
        limit = None if raw == "" else max(0, min(100000, int(raw)))
    except ValueError:
        flash("Anna vientiraja numerona.", "danger")
        return redirect(url_for("admin.customers_list"))
    organization.export_daily_limit = limit
    log_audit(
        "customer_export_limit_changed",
        user_id=current_user.id,
        organization_id=organization.id,
        target_type="organization",
        target_id=organization.id,
        metadata={"limit": limit},
    )
    db.session.commit()
    default = current_app.config.get("EXPORT_DAILY_ROWS", 200)
    shown = f"oletus {default}" if limit is None else ("ei rajaa" if limit == 0 else str(limit))
    flash(f"{organization.name}: liidien vientiraja {shown} riviä päivässä.", "success")
    return redirect(url_for("admin.customers_list"))


@admin_bp.route("/customers/<int:organization_id>/targets-visibility", methods=["POST"])
@login_required
@require_role("superadmin")
@require_2fa
def set_customer_visibility_route(organization_id: int):
    """How many targets the customer sees at a time and the lowest class
    (A Kuuma / B Hyvä / C Seurattava). Raising them releases more at once;
    lowering them hides nothing that is already visible."""
    from app.core.audit import log_audit
    from app.listings.target_services import release_targets
    from app.users.models import Organization

    organization = db.session.get(Organization, organization_id)
    if organization is None:
        abort(404)
    try:
        limit = max(0, min(5000, int(request.form.get("limit") or 0)))
    except ValueError:
        flash("Anna näkyvien kohteiden määrä numerona.", "danger")
        return redirect(url_for("admin.customers_list"))
    tier = (request.form.get("min_tier") or "B").upper()
    if tier not in ("A", "B", "C"):
        tier = "B"
    organization.targets_visible_limit = limit
    organization.targets_min_tier = tier
    log_audit(
        "customer_targets_visibility_changed",
        user_id=current_user.id,
        organization_id=organization.id,
        target_type="organization",
        target_id=organization.id,
        metadata={"limit": limit, "min_tier": tier},
    )
    db.session.commit()
    released = release_targets(organization.id)
    db.session.commit()
    flash(
        f"{organization.name}: näkyvissä enintään {limit or 'kaikki'} kohdetta, luokat A–{tier}"
        + (f". {released} uutta tuli näkyviin." if released else "."),
        "success",
    )
    return redirect(url_for("admin.customers_list"))


@admin_bp.route("/customers/<int:organization_id>/active", methods=["POST"])
@login_required
@require_role("superadmin")
@require_2fa
def set_customer_active_route(organization_id: int):
    """Switch a customer organization off or back on. Off: its users cannot
    sign in, open sessions end, API keys stop working. Data is kept."""
    from app.core.audit import log_audit
    from app.users.models import Organization

    organization = db.session.get(Organization, organization_id)
    if organization is None:
        abort(404)
    organization.is_active = request.form.get("active") == "1"
    reactivated_users = 0
    if organization.is_active:
        # A customer created as inactive also had its admin and profiles
        # switched off; "Ota käyttöön" turns the whole customer on. Users an
        # admin deactivated later are left alone (an audit entry exists).
        from app.core.audit import AuditLog
        from app.search.models import SearchProfile
        from app.search.profile_services import activate_profile
        from app.users.models import User

        deactivated_by_hand = {
            row.target_id
            for row in AuditLog.query.filter_by(action="user_deactivated", organization_id=organization.id)
        }
        for user in User.query.filter_by(organization_id=organization.id, is_active=False):
            if user.id not in deactivated_by_hand:
                user.is_active = True
                reactivated_users += 1
        if reactivated_users:
            for profile in SearchProfile.query.filter_by(organization_id=organization.id, is_active=False):
                activate_profile(profile)
    log_audit(
        "organization_activated" if organization.is_active else "organization_deactivated",
        user_id=current_user.id,
        organization_id=organization.id,
        target_type="organization",
        target_id=organization.id,
    )
    db.session.commit()
    flash(
        f"{organization.name}: "
        + ("otettu käyttöön" if organization.is_active else "poistettu käytöstä")
        + (f" ({reactivated_users} käyttäjää aktivoitu)." if reactivated_users else "."),
        "success",
    )
    return redirect(url_for("admin.customers_list"))


@admin_bp.route("/users/<int:user_id>/reset-2fa", methods=["POST"])
@login_required
@require_role("superadmin")
@require_2fa
def reset_user_two_factor_route(user_id: int):
    """A user lost their phone and backup codes: clear the second factor so
    they set it up again at the next sign-in (2FA stays mandatory)."""
    from app.auth.models import BackupCode
    from app.core.audit import log_audit
    from app.users.models import User

    user = db.session.get(User, user_id)
    if user is None:
        abort(404)
    if user.id == current_user.id:
        flash("Et voi nollata omaa kaksivaiheista tunnistautumistasi.", "danger")
    else:
        user.totp_enabled = False
        user.totp_secret = None
        BackupCode.query.filter_by(user_id=user.id).delete(synchronize_session=False)
        log_audit(
            "two_factor_reset",
            user_id=current_user.id,
            organization_id=user.organization_id,
            target_type="user",
            target_id=user.id,
            metadata={"email": user.email},
        )
        db.session.commit()
        flash(
            f"Kaksivaiheinen tunnistautuminen nollattu: {user.email}. "
            "Käyttäjä ottaa sen uudelleen käyttöön seuraavalla kirjautumisella.",
            "success",
        )
    if user.organization_id:
        return redirect(url_for("settings.team_members", organization_id=user.organization_id))
    return redirect(url_for("admin.customers_list"))


AUDIT_ACTION_LABELS_FI = {
    "login_success": "Kirjautuminen",
    "login_failed": "Epäonnistunut kirjautuminen",
    "logout": "Uloskirjautuminen",
    "customer_invited": "Asiakas kutsuttu",
    "targets_transferred": "Kohteita siirretty liideiksi",
    "targets_fetched": "Kohteita haettu (poistettu Hae kohteita -painike)",
    "leads_imported": "Liidejä tuotu tiedostosta",
    "leads_purged": "Liidit poistettu",
    "lead_archived": "Liidi arkistoitu",
    "lead_restored": "Liidi palautettu",
    "lead_anonymized": "Liidi anonymisoitu",
    "organization_activated": "Organisaatio otettu käyttöön",
    "organization_deactivated": "Organisaatio poistettu käytöstä",
    "two_factor_reset": "2FA nollattu",
    "backup_created": "Varmuuskopio luotu",
    "backup_failed": "Varmuuskopiointi epäonnistui",
    "email_template_created": "Sähköpostimalli luotu",
    "email_template_updated": "Sähköpostimalli muokattu",
    "api_key_created": "API-avain luotu",
    "api_key_revoked": "API-avain poistettu käytöstä",
    "customer_onboarded": "Asiakas luotu",
    "customer_invite_accepted": "Asiakas hyväksyi kutsun",
    "customer_invite_renewed": "Asiakaskutsu uusittu",
    "organization_deleted": "Organisaatio poistettu pysyvästi",
    "organization_features_updated": "Asiakkaan toiminnot muutettu",
    "source_activated": "Hakuprofiili aktivoitu",
    "catalogue_import": "Kohteita tuotu katalogiin",
    "customer_targets_visibility_changed": "Asiakkaan näkyvät kohteet muutettu",
    "customer_export_limit_changed": "Asiakkaan vientiraja muutettu",
    "export_blocked": "Liidien vienti estetty (raja tai rooli)",
    "leads_exported": "Liidejä viety CSV:nä",
    "crm_file_exported": "CRM-tuontitiedosto ladattu",
    "announcement_sent": "Asiakastiedote lähetetty",
    "activity_alert_sent": "Asiakasseurannan hälytys lähetetty",
    "catalogue_offices_import": "Isännöintitoimistoja tuotu",
    "catalogue_alert_sent": "Katalogihälytys lähetetty",
    "account_email_sent": "Tiliviesti lähetetty (kutsu / salasana)",
    "account_email_failed": "Tiliviestin lähetys epäonnistui",
    "email_test_sent": "Testiviesti lähetetty",
    "email_test_failed": "Testiviestin lähetys epäonnistui",
    "email_sent": "Sähköposti lähetetty liidille",
    "email_failed": "Sähköposti liidille epäonnistui",
    "email_reply_received": "Vastaus saapui",
    "email_webhook_received": "Mailgun-tapahtuma",
    "email_settings_updated": "Sähköpostiasetukset muutettu",
    "email_template_deleted": "Sähköpostimalli poistettu",
    "mailgun_domain_registered": "Lähetysdomain rekisteröity",
    "mailgun_domain_verified": "Lähetysdomain tarkistettu",
    "user_created": "Käyttäjä luotu",
    "user_deleted": "Käyttäjä poistettu",
    "user_activated": "Käyttäjä aktivoitu",
    "user_deactivated": "Käyttäjä poistettu käytöstä",
    "role_changed": "Rooli vaihdettu",
    "password_changed": "Salasana vaihdettu",
    "2fa_enabled": "2FA otettu käyttöön",
    "2fa_backup_code_used": "2FA-varakoodi käytetty",
    "lead_created": "Liidi luotu",
    "lead_updated": "Liidi muokattu",
    "lead_lost": "Liidi merkitty hävityksi",
    "lead_routing_applied": "Uuden liidin oletukset asetettu",
    "lead_settings_updated": "Liidien oletukset muutettu",
    "search_profile_created": "Hakuprofiili luotu",
    "search_profile_updated": "Hakuprofiili muokattu",
    "search_profile_deleted": "Hakuprofiili poistettu",
    "search_test_job_created": "Testihaku luotu (vanha)",
    "proposal_accepted": "Tarjous hyväksytty",
    "gdpr_anonymization_requested": "Anonymisointi pyydetty",
    "gdpr_consent_given": "Suostumus annettu",
    "gdpr_data_exported": "Tiedot viety",
    "gdpr_retention_anonymized": "Säilytysajan ylittäneet anonymisoitu",
    "backup_restored": "Varmuuskopio palautettu",
    "backup_restore_failed": "Varmuuskopion palautus epäonnistui",
}


@admin_bp.route("/audit-log", methods=["GET"])
@login_required
@require_role("superadmin")
@require_2fa
def audit_log():
    """Who did what: the audit trail the app has always written, browsable."""
    from app.users.models import AuditLog, Organization

    organization_id = request.args.get("org", type=int)
    action = (request.args.get("action") or "").strip()
    page = max(1, request.args.get("page", 1, type=int) or 1)

    query = AuditLog.query
    if organization_id:
        query = query.filter(AuditLog.organization_id == organization_id)
    if action:
        query = query.filter(AuditLog.action == action)
    pagination = query.order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).paginate(
        page=page, per_page=50, error_out=False
    )
    organizations = Organization.query.order_by(Organization.name.asc()).all()
    actions = [row[0] for row in db.session.query(AuditLog.action).distinct().order_by(AuditLog.action).all()]
    return render_template(
        "admin/audit_log.html",
        pagination=pagination,
        entries=pagination.items,
        organizations=organizations,
        organization_names={o.id: o.name for o in organizations},
        actions=actions,
        action_labels=AUDIT_ACTION_LABELS_FI,
        selected_org=organization_id,
        selected_action=action,
    )


@admin_bp.route("/organizations", methods=["POST"])
@login_required
@require_role("superadmin")
@require_2fa
def create_organization_route():
    name = request.form.get("name", "").strip()
    slug = request.form.get("slug", "").strip().lower()
    try:
        org = create_organization(name, slug)
        org.enabled_features = []  # optional modules are switched on per customer
        db.session.commit()
        flash(f"Organisaatio luotu: {org.name}", "success")
    except UserServiceError as exc:
        db.session.rollback()
        flash(exc.message, "danger")
    return redirect(url_for("admin.dashboard"))


@admin_bp.route("/customers/<int:organization_id>/delete", methods=["POST"])
@login_required
@require_role("superadmin")
@require_2fa
def delete_customer_route(organization_id: int):
    """Permanently delete a customer organization with all its data. The
    operator types the organization's name to confirm."""
    from app.admin.org_purge import OrganizationPurgeError, purge_organization
    from app.core.audit import log_audit
    from app.users.models import Organization

    organization = db.session.get(Organization, organization_id)
    if organization is None:
        abort(404)
    typed = " ".join((request.form.get("confirm_name") or "").split())
    if typed != " ".join(organization.name.split()):
        flash("Organisaatiota ei poistettu: kirjoita sen nimi täsmälleen vahvistukseksi.", "warning")
        return redirect(url_for("admin.customers_list"))
    name = organization.name
    try:
        counts = purge_organization(organization_id, dry_run=False)
        log_audit(
            "organization_deleted",
            user_id=current_user.id,
            target_type="organization",
            target_id=organization_id,
            metadata={"name": name, "rows": counts},
        )
        db.session.commit()
    except OrganizationPurgeError as exc:
        db.session.rollback()
        flash(exc.message, "danger")
        return redirect(url_for("admin.customers_list"))
    flash(
        f"Organisaatio {name} poistettu pysyvästi ({counts.get('users', 0)} käyttäjää, "
        f"{counts.get('leads', 0)} liidiä, {counts.get('listing_matches', 0)} kohdeosumaa).",
        "success",
    )
    return redirect(url_for("admin.customers_list"))


@admin_bp.route("/customers/new", methods=["GET", "POST"])
@login_required
@require_role("superadmin")
@require_2fa
def create_customer_route():
    if request.method == "GET":
        return render_template(
            "admin/customer_onboarding.html",
            remonttityypit=REMONTTITYYPIT,
            finnish_regions=FINNISH_REGIONS,
            form_data={},
        )

    types = request.form.getlist("remonttityypit") or [request.form.get("remonttityyppi", "")]
    form_data = {
        "organization_name": request.form.get("organization_name", "").strip(),
        "admin_name": request.form.get("admin_name", "").strip(),
        "admin_email": request.form.get("admin_email", "").strip(),
        "temporary_password": request.form.get("temporary_password", "").strip(),
        "search_profile_name": request.form.get("search_profile_name", "").strip(),
        "remonttityypit": [t.strip() for t in types if t.strip()],
        "regions": form_regions(request.form),
        "region_mode": request.form.get("region_mode", ""),
        "source": (request.form.get("source") or "oikotie").strip(),
        "is_active": request.form.get("is_active") == "y",
    }

    try:
        if not form_data["regions"]:
            raise CustomerOnboardingError("Valitse alue, jolla asiakas tekee urakoita.", "missing_regions")
        result = create_customer(
            actor=current_user,
            organization_name=form_data["organization_name"],
            admin_email=form_data["admin_email"],
            admin_password=form_data["temporary_password"] or None,
            admin_name=form_data["admin_name"] or None,
            search_profile_name=form_data["search_profile_name"] or None,
            remonttityypit=form_data["remonttityypit"],
            regions=form_data["regions"],
            source=form_data["source"],
            is_active=form_data["is_active"],
        )
        db.session.commit()
    except CustomerOnboardingError as exc:
        db.session.rollback()
        flash(exc.message, "danger")
        return render_template(
            "admin/customer_onboarding.html",
            remonttityypit=REMONTTITYYPIT,
            finnish_regions=FINNISH_REGIONS,
            form_data=form_data,
        )

    _store_onboarding_result(
        {
            "organization_name": result.organization.name,
            "organization_slug": result.organization.slug,
            "admin_email": result.admin_user.email,
            "admin_name": form_data["admin_name"] or None,
            "search_profile_name": result.search_profile_name,
            "temporary_password": result.temporary_password,
            "is_active": result.organization.is_active,
            "login_url": external_url("auth.login"),
        }
    )
    return redirect(url_for("admin.create_customer_result"))


@admin_bp.route("/customers/result")
@login_required
@require_role("superadmin")
@require_2fa
def create_customer_result():
    result = _consume_onboarding_result()
    if not result:
        flash("Asiakkaan luontitulosta ei ole enää saatavilla.", "warning")
        return redirect(url_for("admin.create_customer_route"))
    return render_template("admin/customer_onboarding_result.html", result=result)


def _store_invite_result(result: dict) -> None:
    from app.core import one_time_secrets

    one_time_secrets.remember("invite_result", result, current_user.id)


def _consume_invite_result() -> dict | None:
    from app.core import one_time_secrets

    return one_time_secrets.consume("invite_result", current_user.id)


def fi_email_error(error: str | None) -> str | None:
    """Why an account e-mail did not go out, in Finnish for the operator."""
    if not error:
        return None
    known = {
        "sending_disabled": "Sähköpostin lähetys on kytketty pois (EMAIL_SENDING_ENABLED).",
        "invalid_email": "Sähköpostiosoite ei kelpaa.",
        "Email sending is not configured.": "Mailgunia ei ole määritetty (MAILGUN_API_KEY / MAILGUN_DOMAIN puuttuu).",
    }
    return known.get(error, f"Mailgun: {error}")


def _send_invite_and_store_result(*, organization, invite, token) -> None:
    from app import to_helsinki
    from app.admin.models import INVITE_DEFAULT_TTL_DAYS
    from app.email.services import EmailService

    invite_url = external_url("invite.accept_invite", token=token)
    sent = EmailService.send_customer_invite_email(
        to_email=invite.email,
        invite_url=invite_url,
        organization_name=organization.name,
        ttl_days=INVITE_DEFAULT_TTL_DAYS,
    )
    _store_invite_result(
        {
            "organization_name": organization.name,
            "admin_email": invite.email,
            "email_sent": bool(sent and sent.get("success")),
            "email_error": fi_email_error((sent or {}).get("error")),
            "invite_url": invite_url,
            "expires_at_label": to_helsinki(invite.expires_at).strftime("%d.%m.%Y klo %H.%M"),
        }
    )


@admin_bp.route("/customers/invite", methods=["GET", "POST"])
@login_required
@require_role("superadmin")
@require_2fa
def create_invite_route():
    if request.method == "GET":
        return render_template(
            "admin/customer_invite.html",
            remonttityypit=REMONTTITYYPIT,
            feature_catalog=FEATURE_CATALOG,
            form_data={},
        )

    allowed_features = request.form.getlist("allowed_features")
    form_data = {
        "organization_name": request.form.get("organization_name", "").strip(),
        "admin_email": request.form.get("admin_email", "").strip(),
        "search_profile_name": request.form.get("search_profile_name", "").strip(),
        "remonttityypit": [
            t.strip()
            for t in (request.form.getlist("remonttityypit") or [request.form.get("remonttityyppi", "")])
            if t.strip()
        ],
        "source": (request.form.get("source") or "oikotie").strip(),
        "allowed_features": allowed_features,
    }

    try:
        result = create_invite(
            actor=current_user,
            organization_name=form_data["organization_name"],
            admin_email=form_data["admin_email"],
            search_profile_name=form_data["search_profile_name"] or None,
            remonttityypit=form_data["remonttityypit"],
            source=form_data["source"],
            allowed_features=allowed_features,
        )
        db.session.commit()
    except InviteServiceError as exc:
        db.session.rollback()
        flash(exc.message, "danger")
        return render_template(
            "admin/customer_invite.html",
            remonttityypit=REMONTTITYYPIT,
            feature_catalog=FEATURE_CATALOG,
            form_data=form_data,
        )

    _send_invite_and_store_result(organization=result.organization, invite=result.invite, token=result.token)
    db.session.commit()
    return redirect(url_for("admin.create_invite_result"))


@admin_bp.route("/customers/invite/result")
@login_required
@require_role("superadmin")
@require_2fa
def create_invite_result():
    result = _consume_invite_result()
    if not result:
        flash("Kutsun tulosta ei ole enää saatavilla.", "warning")
        return redirect(url_for("admin.create_invite_route"))
    return render_template("admin/customer_invite_result.html", result=result)


@admin_bp.route("/customers/invite/<int:invite_id>/renew", methods=["POST"])
@login_required
@require_role("superadmin")
@require_2fa
def renew_invite_route(invite_id: int):
    from app.admin.models import CustomerInvite

    invite = db.session.get(CustomerInvite, invite_id)
    if invite is None:
        abort(404)
    if invite.accepted_at is not None:
        flash("Kutsu on jo hyväksytty: asiakkaalla on tunnukset.", "info")
        return redirect(url_for("admin.customers_list"))

    result = renew_invite(invite, actor=current_user)
    db.session.commit()
    _send_invite_and_store_result(organization=result.organization, invite=result.invite, token=result.token)
    db.session.commit()
    return redirect(url_for("admin.create_invite_result"))


@admin_bp.route("/customers/profiles/<int:profile_id>/activate-source", methods=["POST"])
@login_required
@require_role("superadmin")
@require_2fa
def activate_source_route(profile_id: int):
    profile = db.session.get(SearchProfile, profile_id)
    if profile is None:
        abort(404)

    try:
        activate_source(profile, actor=current_user)
        db.session.commit()
        flash(
            f"Hakuprofiili aktivoitu: {profile.name}. Osumat näkyvät asiakkaan "
            "Kohteet-sivulla noin 10 minuutin kuluttua.",
            "success",
        )
    except InviteServiceError as exc:
        db.session.rollback()
        flash(exc.message, "danger")
    return redirect(url_for("admin.customers_list"))


@admin_bp.route("/customers/<int:organization_id>/features", methods=["POST"])
@login_required
@require_role("superadmin")
@require_2fa
def update_customer_features_route(organization_id: int):
    from app.core.audit import log_audit
    from app.users.models import Organization

    organization = db.session.get(Organization, organization_id)
    if organization is None:
        abort(404)
    features = [key for key in FEATURE_CATALOG if key in request.form.getlist("features")]
    organization.enabled_features = features
    log_audit(
        "organization_features_updated",
        user_id=current_user.id,
        organization_id=organization.id,
        target_type="organization",
        target_id=organization.id,
        metadata={"enabled_features": features},
    )
    db.session.commit()
    flash(f"Toiminnot päivitetty: {organization.name}.", "success")
    return redirect(url_for("admin.customers_list"))


@admin_bp.route("/system")
@login_required
@require_role("superadmin")
@require_2fa
def system_status():
    """Järjestelmän tila: email, backups, keys and migrations at a glance."""
    from app.admin.system_check import run_checks, summary

    checks = run_checks()
    groups: dict[str, list] = {}
    for check in checks:
        groups.setdefault(check["group"], []).append(check)
    return render_template("admin/system.html", groups=groups, summary=summary(checks))


@admin_bp.route("/catalogue")
@login_required
@require_role("superadmin")
@require_2fa
def catalogue_status():
    from app.listings.services import catalogue_health

    from app.listings.models import PropertyManagerOffice

    return render_template(
        "admin/catalogue.html",
        health=catalogue_health(),
        remonttityypit=REMONTTITYYPIT,
        office_count=PropertyManagerOffice.query.count(),
        offices_missing=_offices_missing_summary(),
    )


def _offices_missing_summary() -> dict:
    from app.listings.contacts import offices_missing_phone

    data = offices_missing_phone(limit=1)
    return {"offices": data["offices"], "listings": data["listings"]}


@admin_bp.route("/housing")
@login_required
@require_role("superadmin")
@require_2fa
def housing_status():
    """Taloyhtiöt: one company across every source (internal, never shown to customers)."""
    from app.listings.housing_registry import housing_overview

    return render_template("admin/housing.html", overview=housing_overview(request.args.get("q")))


@admin_bp.route("/registry")
@login_required
@require_role("superadmin")
@require_2fa
def registry_status():
    """Julkiset rekisterit (Ryhti, PRH): internal preview, never shown to customers."""
    from app.registry.models import SIGNAL_KINDS
    from app.registry.services import registry_overview

    municipality = (request.args.get("kunta") or "").strip() or None
    kind = request.args.get("tyyppi") if request.args.get("tyyppi") in SIGNAL_KINDS else None
    return render_template(
        "admin/registry.html",
        overview=registry_overview(municipality=municipality, kind=kind),
        selected_municipality=municipality or "",
        selected_kind=kind or "",
    )


@admin_bp.route("/catalogue/import", methods=["POST"])
@login_required
@require_role("superadmin")
@require_2fa
def catalogue_import():
    """CSV or Excel import of listings from a source other than the Oikotie crawler."""
    from app.core.audit import log_audit
    from app.core.table_files import TableFileError, read_upload
    from app.listings.import_services import import_listings, parse_listing_csv
    from app.listings.services import ListingServiceError

    upload = request.files.get("file")
    if upload is None or not upload.filename:
        flash("Valitse tiedosto (Excel tai CSV).", "danger")
        return redirect(url_for("admin.catalogue_status"))
    try:
        rows = parse_listing_csv(read_upload(upload))
        result = import_listings(rows)
    except (ListingServiceError, TableFileError) as exc:
        db.session.rollback()
        flash(exc.message, "danger")
        return redirect(url_for("admin.catalogue_status"))

    log_audit(
        action="catalogue_import",
        user_id=current_user.id,
        organization_id=None,
        target_type="listing",
        target_id=None,
        metadata={k: v for k, v in result.items() if k != "errors"} | {"errors": len(result["errors"])},
    )
    db.session.commit()
    flash(
        f"Tuotu {result['created']} uutta ja päivitetty {result['updated']} kohdetta. "
        f"Asiakkaiden Kohteet-sivuille tuli {result['matches']} osumaa, "
        f"AI-analyysiin jonossa {result['queued']}.",
        "success",
    )
    if result["errors"]:
        shown = "; ".join(f"rivi {rows[e['row'] - 1].line}: {e['error']}" for e in result["errors"][:8])
        more = len(result["errors"]) - 8
        flash(
            f"{len(result['errors'])} riviä ohitettiin. {shown}" + (f" (+{more} muuta)" if more > 0 else ""),
            "warning",
        )
    return redirect(url_for("admin.catalogue_status"))


@admin_bp.route("/catalogue/offices/import", methods=["POST"])
@login_required
@require_role("superadmin")
@require_2fa
def catalogue_offices_import():
    """CSV or Excel import of property management offices (isännöintitoimistot):
    business ID, address, switchboard, email and website for the office pages."""
    from app.core.audit import log_audit
    from app.core.table_files import TableFileError, read_upload
    from app.listings.contacts import OfficeImportError, import_offices, parse_office_csv

    # the form on the "Isännöitsijöiden numerot" page comes back to that page
    back = url_for("admin.catalogue_offices" if request.form.get("next") == "offices" else "admin.catalogue_status")
    upload = request.files.get("file")
    if upload is None or not upload.filename:
        flash("Valitse tiedosto (Excel tai CSV).", "danger")
        return redirect(back)
    try:
        rows = parse_office_csv(read_upload(upload))
        result = import_offices(rows)
    except (OfficeImportError, TableFileError) as exc:
        db.session.rollback()
        flash(exc.message, "danger")
        return redirect(back)
    log_audit(
        action="catalogue_offices_import",
        user_id=current_user.id,
        organization_id=None,
        target_type="property_manager_office",
        target_id=None,
        metadata={"created": result["created"], "updated": result["updated"], "errors": len(result["errors"])},
    )
    db.session.commit()
    from app.listings.contacts import apply_office_contacts

    shared = apply_office_contacts()
    flash(
        f"Isännöintitoimistoja: {result['created']} uutta, {result['updated']} päivitetty."
        + (f" {shared['listings']} kohdetta sai toimiston numeron." if shared["listings"] else ""),
        "success",
    )
    if result["errors"]:
        shown = "; ".join(f"rivi {rows[e['row'] - 1].line}: {e['error']}" for e in result["errors"][:8])
        flash(f"{len(result['errors'])} riviä ohitettiin. {shown}", "warning")
    return redirect(back)


@admin_bp.route("/catalogue/offices")
@login_required
@require_role("superadmin")
@require_2fa
def catalogue_offices():
    """Offices whose listings have no phone number, biggest first: one number
    saved here reaches every listing of the office."""
    from app.listings.contacts import offices_missing_phone

    return render_template("admin/offices.html", data=offices_missing_phone(limit=200))


@admin_bp.route("/catalogue/offices/save", methods=["POST"])
@login_required
@require_role("superadmin")
@require_2fa
def catalogue_office_save():
    from app.core.audit import log_audit
    from app.listings.contacts import apply_office_contacts, upsert_office
    from app.listings.normalize import normalize_email, normalize_phone

    name = " ".join((request.form.get("name") or "").split())
    phone = normalize_phone(request.form.get("puhelin"))
    raw_email = (request.form.get("email") or "").strip()
    email = normalize_email(raw_email)
    digits = sum(ch.isdigit() for ch in phone or "")
    if not name or not 5 <= digits <= 15:
        flash("Anna toimiston puhelinnumero.", "danger")
        return redirect(url_for("admin.catalogue_offices"))
    if raw_email and not email:
        flash("Sähköpostiosoite ei ole kelvollinen.", "danger")
        return redirect(url_for("admin.catalogue_offices"))
    city = " ".join((request.form.get("kaupunki") or "").split())[:100]
    office = upsert_office({"name": name, "puhelin": phone, "email": email, "kohteiden_kaupunki": city}, source="hallinta")
    db.session.commit()
    result = apply_office_contacts()
    log_audit(
        action="catalogue_office_phone",
        user_id=current_user.id,
        organization_id=None,
        target_type="property_manager_office",
        target_id=office.id if office else None,
        metadata={"listings": result["listings"], "leads": result["leads"]},
    )
    db.session.commit()
    flash(
        f"{name}{' (' + city + ')' if city else ''}: numero tallennettu. {result['listings']} kohdetta sai numeron"
        + (f", {result['leads']} liidiä päivitettiin." if result["leads"] else "."),
        "success",
    )
    return redirect(url_for("admin.catalogue_offices"))


@admin_bp.route("/catalogue/offices/missing.csv")
@login_required
@require_role("superadmin")
@require_2fa
def catalogue_offices_missing_csv():
    from flask import Response

    from app.listings.contacts import missing_offices_csv

    return Response(
        "\ufeff" + missing_offices_csv(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=flowleads-toimistot-ilman-numeroa.csv"},
    )


@admin_bp.route("/catalogue/offices/import-template.csv")
@login_required
@require_role("superadmin")
@require_2fa
def catalogue_offices_template():
    from flask import Response

    from app.listings.contacts import office_template

    return Response(
        "\ufeff" + office_template(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=flowleads-isannointitoimistot-malli.csv"},
    )


@admin_bp.route("/catalogue/import-template.csv")
@login_required
@require_role("superadmin")
@require_2fa
def catalogue_import_template():
    from flask import Response

    from app.listings.import_services import csv_template

    # BOM so Excel opens the file as UTF-8
    return Response(
        "﻿" + csv_template(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=flowleads-kohteet-malli.csv"},
    )


@admin_bp.route("/api-keys", methods=["GET"])
@login_required
@require_role("superadmin")
@require_2fa
def api_keys():
    """Old bookmark: keys are created per organization in Asetukset ->
    API-avaimet; every organization's keys are listed in Järjestelmäraportit."""
    return redirect(url_for("analytics.admin_reports"))


@admin_bp.route("/predictions/run-batch", methods=["POST"])
@login_required
@require_role("superadmin", "admin")
@require_2fa
def run_predictions_batch():
    from app.leads.permissions import resolve_organization_id

    organization_id = resolve_organization_id()
    from app.analytics.prediction import PredictionService

    result = PredictionService.predict_batch(organization_id)
    flash(
        f"Ennusteet päivitetty: {result['processed']} onnistui, {result['failed']} epäonnistui.",
        "success" if result["failed"] == 0 else "warning",
    )
    return redirect(
        url_for(
            "analytics.forecast",
            organization_id=organization_id,
        )
        if current_user.is_superadmin()
        else url_for("analytics.forecast")
    )


@admin_bp.route("/dev/create-test-jobs", methods=["POST"])
@login_required
@require_role("admin", "superadmin")
@require_2fa
def create_test_jobs_route():
    from flask import current_app

    if not current_app.config.get("ENABLE_TEST_JOBS"):
        abort(403)

    from app.search.job_scheduler import create_missing_test_jobs

    result = create_missing_test_jobs()
    return jsonify(result)


@admin_bp.route("/dev/reset-running-test-jobs", methods=["POST"])
@login_required
@require_role("admin", "superadmin")
@require_2fa
def reset_running_test_jobs_route():
    from flask import current_app

    if not current_app.config.get("ENABLE_TEST_JOBS"):
        abort(403)

    from app.search.job_scheduler import reset_running_test_jobs

    result = reset_running_test_jobs()
    return jsonify(result)


ACTIVITY_PERIODS = (7, 30, 90)


def _activity_days() -> int:
    days = request.args.get("days", 30, type=int)
    return days if days in ACTIVITY_PERIODS else 30


@admin_bp.route("/activity")
@login_required
@require_role("superadmin")
@require_2fa
def customer_activity_page():
    """Asiakasseuranta: what each customer does with the targets (app/admin/activity_services.py)."""
    from app.admin.activity_services import customer_activity

    days = _activity_days()
    return render_template(
        "admin/activity.html", rows=customer_activity(days=days), days=days, periods=ACTIVITY_PERIODS
    )


@admin_bp.route("/activity/<int:organization_id>")
@login_required
@require_role("superadmin")
@require_2fa
def customer_activity_detail_page(organization_id: int):
    from app.admin.activity_services import EVENT_LABELS, customer_activity_detail, event_detail

    days = _activity_days()
    detail = customer_activity_detail(organization_id, days=days)
    if detail is None:
        abort(404)
    return render_template(
        "admin/activity_detail.html",
        detail=detail,
        days=days,
        periods=ACTIVITY_PERIODS,
        event_labels=EVENT_LABELS,
        event_detail=event_detail,
    )


@admin_bp.route("/announcements", methods=["GET", "POST"])
@login_required
@require_role("superadmin")
@require_2fa
def announcements_page():
    """Asiakastiedotteet: one e-mail to many customers through Mailgun (app/admin/announcement_services.py)."""
    from app.admin.announcement_services import (
        AUDIENCES,
        AnnouncementError,
        recent_announcements,
        recipients,
        send_announcement,
    )
    from app.core.messages_fi import fi_message
    from app.email.services import email_sending_enabled
    from app.users.models import Organization

    if not current_app.config.get("ANNOUNCEMENTS_ENABLED", True):
        abort(404)
    form = {
        "subject": (request.form.get("subject") or "").strip(),
        "body": request.form.get("body") or "",
        "audience": request.form.get("audience") or "admins",
        "organization_ids": [int(v) for v in request.form.getlist("organization_ids") if v.isdigit()],
    }
    if form["audience"] not in AUDIENCES:
        form["audience"] = "admins"
    action = request.form.get("action") if request.method == "POST" else None
    preview = None
    if action in ("test", "send"):
        try:
            _announcement, outcome = send_announcement(
                subject=form["subject"],
                body=form["body"],
                audience=form["audience"],
                organization_ids=form["organization_ids"],
                sender=current_user,
                test_only=action == "test",
            )
        except AnnouncementError as exc:
            flash(fi_message(str(exc)), "danger")
        else:
            if action == "test":
                if outcome["failed"]:
                    flash(f"Testiviesti epäonnistui: {outcome['failures'][0]['error']}", "danger")
                else:
                    flash(f"Testiviesti lähetetty osoitteeseen {current_user.email}.", "success")
            else:
                flash(
                    f"Tiedote lähetetty {outcome['sent']} vastaanottajalle."
                    + (f" {outcome['failed']} epäonnistui." if outcome["failed"] else ""),
                    "warning" if outcome["failed"] else "success",
                )
                return redirect(url_for("admin.announcements_page"))
    try:
        preview = recipients(form["audience"], form["organization_ids"])
    except AnnouncementError:
        preview = []
    return render_template(
        "admin/announcements.html",
        form=form,
        audiences=AUDIENCES,
        organizations=Organization.query.filter_by(is_active=True).order_by(Organization.name).all(),
        preview=preview,
        history=recent_announcements(),
        sending_enabled=email_sending_enabled(),
        mail_from=f"{current_app.config.get('MAILGUN_FROM_NAME') or 'FlowLeads'} <{current_app.config.get('MAILGUN_FROM_EMAIL') or 'osoite puuttuu'}>",
        from_missing=not current_app.config.get("MAILGUN_FROM_EMAIL"),
    )


@admin_bp.route("/data-quality")
@login_required
@require_role("superadmin")
@require_2fa
def data_quality_page():
    """Datan laatu: how complete and clean the catalogue is (app/listings/quality.py)."""
    from app.listings.quality import data_quality
    from app.listings.services import catalogue_health

    return render_template("admin/data_quality.html", quality=data_quality(), problems=catalogue_health()["problems"])
