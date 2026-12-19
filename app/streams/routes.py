from __future__ import annotations

from datetime import datetime, timezone

from flask import abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from app.core.audit import log_audit
from app.core.permissions import require_role
from app.extensions import db
from app.leads.models import PipelineStage
from app.streams.services import LeadRoutingService
from app.users.models import Organization, User


def _format_user_label(user: User) -> str:
    local_part = (user.email or "").split("@")[0].strip()
    parts = [p for p in local_part.replace(".", " ").replace("_", " ").split(" ") if p]
    if not parts:
        return user.email
    return " ".join(part.capitalize() for part in parts)


def _relative_time_fi(value, now: datetime) -> str:
    if not value:
        return "Ei vielä"
    if value.tzinfo is None and now.tzinfo is not None:
        value = value.replace(tzinfo=now.tzinfo)  # SQLite returns naive UTC
    diff = now - value
    seconds = int(diff.total_seconds())
    if seconds < 3600:
        return f"{max(1, seconds // 60)} min sitten"
    if seconds < 86400:
        return f"{seconds // 3600}h sitten"
    return f"{seconds // 86400} pv sitten"


def register_stream_settings_routes(settings_bp):
    @settings_bp.route("/leads", methods=["GET", "POST"])
    @login_required
    @require_role("admin", "superadmin")
    def lead_settings():
        from app.core.tenant import resolve_organization_id

        organization_id = resolve_organization_id()
        if db.session.get(Organization, organization_id) is None:
            abort(404)

        if request.method == "POST":
            settings = LeadRoutingService.get_settings(organization_id)
            stage_raw = request.form.get("default_pipeline_stage_id")
            owner_raw = request.form.get("default_owner_id")
            tags_raw = request.form.get("default_tags") or ""
            default_industry = (request.form.get("default_industry") or "").strip() or None
            default_region = (request.form.get("default_region") or "").strip() or None
            daily_digest_enabled = request.form.get("daily_digest_enabled") == "y"
            targets_digest_enabled = request.form.get("targets_digest_enabled") == "y"

            try:
                stage_id = int(stage_raw) if stage_raw else None
                owner_id = int(owner_raw) if owner_raw else None
            except (TypeError, ValueError):
                flash("Virheellinen arvo.", "danger")
                return redirect(url_for("settings.lead_settings", organization_id=organization_id))

            tags = [item.strip() for item in tags_raw.split(",") if item.strip()]

            if stage_id:
                stage = PipelineStage.query.filter_by(
                    id=stage_id,
                    organization_id=organization_id,
                ).first()
                if not stage:
                    flash("Virheellinen vaihe.", "danger")
                    return redirect(url_for("settings.lead_settings", organization_id=organization_id))

            if owner_id:
                owner = User.query.filter_by(
                    id=owner_id,
                    organization_id=organization_id,
                    is_active=True,
                ).first()
                if not owner:
                    flash("Virheellinen omistaja.", "danger")
                    return redirect(url_for("settings.lead_settings", organization_id=organization_id))

            settings.default_pipeline_stage_id = stage_id
            settings.default_owner_id = owner_id
            settings.default_tags = tags
            settings.default_industry = default_industry
            settings.default_region = default_region
            settings.daily_digest_enabled = daily_digest_enabled
            # the "new targets" digest (also switchable on Kohteet) lives in the
            # organization's task settings; both digests are set here together
            from app.listings.target_services import DIGEST_FREQUENCIES
            from app.tasks.settings import get_organization_settings

            task_settings = get_organization_settings(organization_id)
            task_settings.targets_digest_enabled = targets_digest_enabled
            if request.form.get("targets_digest_frequency") in DIGEST_FREQUENCIES:
                task_settings.targets_digest_frequency = request.form["targets_digest_frequency"]
            log_audit(
                "lead_settings_updated",
                user_id=current_user.id,
                organization_id=organization_id,
                target_type="org_lead_settings",
                target_id=settings.id,
                metadata={
                    "default_pipeline_stage_id": stage_id,
                    "default_owner_id": owner_id,
                    "default_tags": tags,
                    "default_industry": default_industry,
                    "default_region": default_region,
                    "daily_digest_enabled": daily_digest_enabled,
                    "targets_digest_enabled": targets_digest_enabled,
                },
            )
            db.session.commit()
            flash("Asetukset tallennettu", "success")
            return redirect(url_for("settings.lead_settings", organization_id=organization_id))

        settings = LeadRoutingService.get_settings(organization_id)
        stages = (
            PipelineStage.query.filter_by(organization_id=organization_id)
            .order_by(PipelineStage.order_index.asc())
            .all()
        )
        users = (
            User.query.filter_by(organization_id=organization_id, is_active=True)
            .order_by(User.email.asc())
            .all()
        )
        user_display_map = {user.id: _format_user_label(user) for user in users}
        now = datetime.now(timezone.utc)
        from app.tasks.settings import get_organization_settings

        return render_template(
            "settings/lead_settings.html",
            targets_digest_enabled=get_organization_settings(organization_id).targets_digest_enabled,
            targets_digest_frequency=get_organization_settings(organization_id).targets_digest_frequency,
            settings=settings,
            stages=stages,
            users=users,
            user_display_map=user_display_map,
            relative_last_lead_at=_relative_time_fi(settings.last_lead_at, now),
            organization_id=organization_id,
        )

    @settings_bp.route("/streams", methods=["GET"])
    @login_required
    @require_role("admin", "superadmin")
    def streams_index():
        return redirect(url_for("settings.lead_settings"), code=302)
