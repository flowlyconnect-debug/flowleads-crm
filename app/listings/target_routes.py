"""Kohteet page: the organization's available targets (catalogue matches that
are not leads yet) and the actions that move them to leads or hide them."""

from __future__ import annotations

from flask import Blueprint, abort, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required

from app.core.audit import log_audit
from app.core.tenant import org_query_suffix, resolve_organization_id
from app.extensions import db
from app.listings.target_services import (
    DIGEST_FREQUENCIES,
    SavedSearchError,
    get_saved_search,
    list_saved_searches,
    save_search,
    FILTER_KEYS,
    SIZE_OPTIONS,
    SORT_OPTIONS,
    TAB_SEGMENTS,
    need_tab_enabled,
    TABS,
    target_filter_options,
    organization_wanted_types,
    count_targets,
    waiting_summary,
    dismiss_targets,
    DISMISS_REASONS,
    dismiss_reason_counts,
    set_dismiss_reason,
    enroll_transferred_leads,
    sequences_for_transfer,
    list_targets,
    restore_targets,
    target_rows,
    transfer_targets,
)
from app.search.constants import ALL_FINLAND_REGION, FINNISH_REGIONS
from app.search.profile_services import (
    SearchProfileServiceError,
    form_regions,
    list_profiles,
    needs_service_area,
    set_service_area,
)

targets_bp = Blueprint("targets", __name__, url_prefix="/targets")

UI_ROLES = ("superadmin", "admin", "user")


@targets_bp.before_request
@login_required
def _ui_users_only():
    if current_user.role not in UI_ROLES:
        abort(403)


def _locked(organization_id: int) -> bool:
    """Target access switched off for the customer, or its contract ended
    (app/billing): the page shows only how many targets there are."""
    from app.billing.services import targets_locked

    return not current_user.is_superadmin() and targets_locked(organization_id)


@targets_bp.before_request
def _targets_access():
    """Without target access only the page itself opens (its locked view);
    the map, the saved searches and every action lead back to it."""
    if not current_user.is_authenticated or current_user.role not in UI_ROLES:
        return None
    if request.endpoint in ("targets.index", "targets.request_access"):
        return None
    organization_id = resolve_organization_id()
    if not _locked(organization_id):
        return None
    if request.method == "POST":
        flash("Target access is off.", "warning")
    return redirect(url_for("targets.index", **org_query_suffix(organization_id)))


def _back(organization_id: int):
    params = dict(org_query_suffix(organization_id))
    tab = request.form.get("tab")
    if tab in TABS and tab != "available":
        params["tab"] = tab
    for key in ("search", "profile_id", "page", *FILTER_KEYS):
        value = (request.form.get(key) or "").strip()
        if value:
            params[key] = value
    return redirect(url_for("targets.index", **params))


_TRANSFERRED_KEY = "targets_transferred_lead_ids"
_REQUESTED_KEY = "targets_access_requested"
_DISMISSED_KEY = "targets_dismissed_match_ids"


def _valid_assignee(organization_id: int, user_id: int | None) -> int | None:
    """Owner for the new leads. Admins may pick anyone in the organization;
    a salesperson's transfers become their own leads."""
    from app.users.models import User

    if current_user.role == "user":
        return current_user.id
    if not user_id:
        return None
    user = db.session.get(User, user_id)
    if user is None or user.organization_id != organization_id or not user.is_active:
        return None
    return user.id


def _selected_ids() -> list[str]:
    """A row's own button sends `single_id`; the bulk bar sends the ticked rows."""
    single = (request.form.get("single_id") or "").strip()
    return [single] if single else request.form.getlist("match_ids")


def _plural(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


def _page_state():
    """The organization, tab, profile, search and filters of the request:
    shared by the list and the map."""
    organization_id = resolve_organization_id()
    tab = request.args.get("tab")
    if tab not in TABS or (tab == "need" and not need_tab_enabled()):
        tab = "available"
    profiles = list_profiles(organization_id)
    profile_id = request.args.get("profile_id", type=int)
    if profile_id not in {p.id for p in profiles}:
        profile_id = None
    search = (request.args.get("search") or "").strip()
    filters = {
        key: (request.args.get(key) or "").strip()
        for key in FILTER_KEYS
        if (request.args.get(key) or "").strip()
    }
    return organization_id, tab, profiles, profile_id, search, filters


def _current_params(search: str, profile_id, filters: dict) -> dict:
    params = dict(filters)
    if search:
        params["search"] = search
    if profile_id:
        params["profile_id"] = str(profile_id)
    return params


_ASK_KEY = "targets_ask"


@targets_bp.route("/ask", methods=["GET"])
def ask():
    """"Kerro mitä etsit": turn the text into the filter bar's filters and show
    the list with them. The page tells how the text was read."""
    from app.listings.nl_search import interpret

    organization_id, tab, _profiles, profile_id, _search, _filters = _page_state()
    text = " ".join((request.args.get("q") or "").split())[:300]
    params = dict(org_query_suffix(organization_id))
    if tab != "available":
        params["tab"] = tab
    if profile_id:
        params["profile_id"] = profile_id
    if not text:
        return redirect(url_for("targets.index", **params))
    result = interpret(text, target_filter_options(organization_id, TABS[tab], segment=TAB_SEGMENTS[tab]))
    params.update(result["params"])
    if result["search"]:
        params["search"] = result["search"]
    session[_ASK_KEY] = {
        "text": text,
        "recognized": result["recognized"][:8],
        "unknown": result["unknown"][:8],
        "source": result["source"],
    }
    return redirect(url_for("targets.index", **params))


@targets_bp.route("/map", methods=["GET"])
def map_view():
    """The same targets as the list (same tab, search and filters) on a map."""
    from flask import current_app

    from app.listings.geo import MAX_MAP_POINTS, map_points

    organization_id, tab, profiles, profile_id, search, filters = _page_state()
    pagination = list_targets(
        organization_id,
        status=TABS[tab],
        profile_id=profile_id,
        search=search,
        filters=filters,
        page=1,
        per_page=MAX_MAP_POINTS,
        segment=TAB_SEGMENTS[tab],
    )
    rows = target_rows(organization_id, pagination.items, organization_wanted_types(organization_id))
    points = map_points(rows)
    from app.core.usage import track

    track("map_view", organization_id=organization_id)
    params = _current_params(search, profile_id, filters)
    if tab != "available":
        params["tab"] = tab
    return render_template(
        "targets/map.html",
        points=points,
        total=pagination.total,
        truncated=pagination.total > MAX_MAP_POINTS,
        approximate=sum(1 for p in points if p["precision"] in ("city", "region")),
        missing=len(rows) - len(points),
        tab=tab,
        filters=filters,
        search=search,
        list_params=params,
        tile_url=current_app.config.get("MAP_TILE_URL") or "",
        tile_attribution=current_app.config.get("MAP_TILE_ATTRIBUTION") or "",
        organization_id=organization_id,
        org_query=org_query_suffix(organization_id),
    )


@targets_bp.route("", methods=["GET"])
def index():
    organization_id, tab, profiles, profile_id, search, filters = _page_state()
    from app.billing.services import targets_locked

    # a superadmin is never locked out, but is told that the customer is and
    # can open the page as the customer sees it (?customer_view=1)
    customer_locked = current_user.is_superadmin() and targets_locked(organization_id)
    if _locked(organization_id) or (customer_locked and request.args.get("customer_view") == "1"):
        from app.users.models import Organization

        from app.billing.plans import PLANS_BY_KEY, DEFAULT_PLAN, VAT_PERCENT, price_label
        from app.listings.target_services import locked_target_summary

        organization = db.session.get(Organization, organization_id)
        summary = locked_target_summary(organization_id)
        plan = PLANS_BY_KEY[DEFAULT_PLAN]
        return render_template(
            "targets/locked.html",
            available_count=summary["total"],
            summary=summary,
            plan=plan,
            plan_price=price_label(plan),
            vat=VAT_PERCENT,
            access_requested=session.get(_REQUESTED_KEY) == organization_id,
            contract_ended=bool(organization and organization.targets_enabled),
            superadmin_preview=customer_locked,
            organization_id=organization_id,
            org_query=org_query_suffix(organization_id),
        )
    target_id = request.args.get("target", type=int)
    pagination = list_targets(
        organization_id,
        status=TABS[tab],
        profile_id=profile_id,
        search=search,
        filters=filters,
        page=request.args.get("page", 1, type=int) or 1,
        segment=TAB_SEGMENTS[tab],
        target_id=target_id,
    )
    if not pagination.items and pagination.total and pagination.page > 1:
        # the last page emptied out (everything on it was moved or hidden)
        args = request.args.to_dict()
        args["page"] = pagination.pages or 1
        return redirect(url_for("targets.index", **args))
    # leads created by the transfer that just happened: shown once, with links
    transferred_leads = []
    lead_ids = session.pop(_TRANSFERRED_KEY, None)
    if lead_ids:
        from app.leads.models import Lead

        transferred_leads = (
            Lead.query.filter(Lead.organization_id == organization_id, Lead.id.in_(lead_ids))
            .order_by(Lead.id.asc())
            .all()
        )
    # targets hidden by the request that just happened: the reason is asked once
    just_dismissed = [str(i) for i in (session.pop(_DISMISSED_KEY, None) or [])]
    can_assign = current_user.role in ("admin", "superadmin")
    assignees = []
    if can_assign:
        from app.users.models import User

        assignees = (
            User.query.filter_by(organization_id=organization_id, is_active=True)
            .order_by(User.email.asc())
            .all()
        )
    from app.tasks.settings import get_organization_settings

    settings = get_organization_settings(organization_id)
    digest_mode = settings.targets_digest_frequency if settings.targets_digest_enabled else "off"
    can_edit_profiles = current_user.role in ("admin", "superadmin")
    ask_service_area = can_edit_profiles and tab == "available" and not target_id and needs_service_area(organization_id)
    db.session.commit()  # the settings row is created on first use
    # targets that matched within the last day carry an "uusi" badge
    from datetime import timedelta, timezone

    from app.listings.services import _now

    day_ago = _now() - timedelta(days=1)
    new_ids = {
        match.id
        for match in pagination.items
        if (seen := match.released_at or match.created_at) is not None
        and (seen if seen.tzinfo else seen.replace(tzinfo=timezone.utc)) > day_ago
    }
    current_params = _current_params(search, profile_id, filters)
    from app.core.usage import track

    track("targets_view", organization_id=organization_id)
    asked = session.pop(_ASK_KEY, None)
    saved_searches = list_saved_searches(organization_id, current_user.id)
    wanted_types = organization_wanted_types(organization_id)
    return render_template(
        "targets/index.html",
        saved_searches=saved_searches,
        asked=asked,
        current_params=current_params,
        active_saved_id=next(
            (s.id for s in saved_searches if (s.params or {}) == current_params and current_params), None
        ),
        new_ids=new_ids,
        digest_mode=digest_mode,
        ask_service_area=ask_service_area,
        finnish_regions=FINNISH_REGIONS,
        target_id=target_id,
        filters=filters,
        filter_options=target_filter_options(organization_id, TABS[tab], filters, segment=TAB_SEGMENTS[tab]),
        sort_options=SORT_OPTIONS,
        size_options=SIZE_OPTIONS,
        transferred_leads=transferred_leads,
        just_dismissed=just_dismissed,
        dismiss_reasons=DISMISS_REASONS,
        dismiss_reason_counts=dismiss_reason_counts(organization_id) if tab == "hidden" else {},
        assignees=assignees,
        transfer_sequences=sequences_for_transfer(organization_id) if TABS[tab] == "pending" else [],
        rows=target_rows(organization_id, pagination.items, wanted_types),
        pagination=pagination,
        tab=tab,
        search=search,
        profile_id=profile_id,
        profiles=profiles,
        available_count=count_targets(organization_id, "pending"),
        need_count=count_targets(organization_id, "pending", segment="need"),
        need_tab=need_tab_enabled(),
        hidden_count=count_targets(organization_id, "dismissed"),
        waiting=waiting_summary(organization_id, TAB_SEGMENTS[tab]) if TABS[tab] == "pending" else {"queued": 0, "below": 0},
        organization_id=organization_id,
        org_query=org_query_suffix(organization_id),
        can_edit_profiles=can_edit_profiles,
        customer_locked=customer_locked,
        rule=_profile_rule(profiles, wanted_types),
    )


def _profile_rule(profiles, wanted_types) -> dict:
    """What decides which targets are shown, for the page header: the
    customer's renovation types and the last start year of the active
    profiles' window (None = any year)."""
    from app.listings.services import _now

    active = [p for p in profiles if p.is_active]
    windows = [p.timing_within_years for p in active]
    from flask import current_app

    window_on = current_app.config.get("PROFILE_TIMING_WINDOW_ENABLED", True)
    until = None if not window_on or not active or any(w is None for w in windows) else _now().year + max(windows)
    return {"types": sorted(wanted_types or []), "until": until}


@targets_bp.route("/request-access", methods=["POST"])
def request_access():
    """The locked page's "Ota kohteet käyttöön": FlowLeads is told, and turns
    the targets on once the monthly contract is agreed (billing is manual)."""
    from app.billing.services import request_targets_access
    from app.users.models import Organization

    organization_id = resolve_organization_id()
    back = redirect(url_for("targets.index", **org_query_suffix(organization_id)))
    if not _locked(organization_id):
        return back
    if session.get(_REQUESTED_KEY) == organization_id:
        flash("Pyyntösi on jo lähetetty. Olemme yhteydessä pian.", "info")
        return back
    organization = db.session.get(Organization, organization_id)
    request_targets_access(organization, actor=current_user)
    log_audit(
        "targets_access_requested",
        user_id=current_user.id,
        organization_id=organization_id,
        target_type="organization",
        target_id=organization_id,
    )
    db.session.commit()
    session[_REQUESTED_KEY] = organization_id
    flash("Kiitos! Pyyntösi on lähetetty. Olemme yhteydessä ja avaamme kohteet heti, kun sopimus on voimassa.", "success")
    return back


@targets_bp.route("/transfer", methods=["POST"])
def transfer():
    organization_id = resolve_organization_id()
    match_ids = _selected_ids()
    if not match_ids:
        flash("Valitse vähintään yksi kohde.", "warning")
        return _back(organization_id)
    assigned_to = _valid_assignee(organization_id, request.form.get("assigned_to", type=int))
    sequence_id = request.form.get("sequence_id", type=int)
    sequence = None
    if sequence_id:
        sequence = next((s for s in sequences_for_transfer(organization_id) if s.id == sequence_id), None)
        if sequence is None:
            flash("Valittua sekvenssiä ei löytynyt tai se ei ole käytössä.", "warning")
            return _back(organization_id)
    result = transfer_targets(organization_id, match_ids, assigned_to=assigned_to)
    if result["lead_ids"]:
        session[_TRANSFERRED_KEY] = result["lead_ids"][:25]
    log_audit(
        "targets_transferred",
        user_id=current_user.id,
        organization_id=organization_id,
        target_type="listing_match",
        target_id=None,
        metadata={k: result[k] for k in ("created", "merged", "failed")} | {"lead_ids": result["lead_ids"][:50]},
    )
    from app.core.usage import track

    track("targets_transferred", result["created"], organization_id=organization_id, commit=False)
    db.session.commit()

    parts = []
    if result["created"]:
        parts.append(_plural(result["created"], "kohde siirretty liidiksi", "kohdetta siirretty liideiksi"))
    if result["merged"]:
        parts.append(
            _plural(
                result["merged"],
                "kohde yhdistetty saman taloyhtiön liidiin",
                "kohdetta yhdistetty saman taloyhtiön liidiin",
            )
        )
    if parts:
        flash(", ".join(parts).capitalize() + ".", "success")
    if result["failed"]:
        flash(f"{result['failed']} kohteen siirto epäonnistui.", "danger")
    if not parts and not result["failed"]:
        flash("Kohteet oli jo käsitelty.", "info")
    if sequence is not None and result["lead_ids"]:
        _start_sequence(organization_id, sequence, result["lead_ids"])
    if request.form.get("call_list") == "1" and result["lead_ids"]:
        _add_to_call_list(organization_id, result["lead_ids"])
    return _back(organization_id)


def _add_to_call_list(organization_id: int, lead_ids: list[int]) -> None:
    """"Lisää soittolistalle": the new leads become today's calls."""
    from app.tasks.call_list import prepare_call_tasks

    added = prepare_call_tasks(organization_id, lead_ids, user_id=current_user.id)
    db.session.commit()
    if added["added"]:
        flash(_plural(added["added"], "liidi lisätty", "liidiä lisätty") + " soittolistalle.", "success")
    if added["no_phone"]:
        count = added["no_phone"]
        flash(
            f"{count} liidiltä puuttuu puhelinnumero, joten "
            + ("sitä" if count == 1 else "niitä")
            + " ei lisätty soittolistalle.",
            "warning",
        )
    if added["already"]:
        flash(_plural(added["already"], "liidi oli", "liidiä oli") + " jo soittolistalla.", "info")


def _start_sequence(organization_id: int, sequence, lead_ids: list[int]) -> None:
    """Second half of "Siirrä liideiksi ja lisää sekvenssiin": the new leads go
    into the chosen email sequence, and the user is told who was left out."""
    enrolled = enroll_transferred_leads(organization_id, lead_ids, sequence.id, enrolled_by=current_user.id)
    log_audit(
        "targets_sequence_started",
        user_id=current_user.id,
        organization_id=organization_id,
        target_type="email_sequence",
        target_id=sequence.id,
        metadata=enrolled,
    )
    db.session.commit()
    if enrolled["enrolled"]:
        flash(
            _plural(enrolled["enrolled"], "liidi lisätty", "liidiä lisätty") + f" sekvenssiin {sequence.name}.",
            "success",
        )
    if enrolled["no_email"]:
        count = enrolled["no_email"]
        flash(
            f"{count} liidiltä puuttuu sähköpostiosoite, joten "
            + ("sitä" if count == 1 else "niitä")
            + " ei lisätty sekvenssiin. Lisää osoite liidille ja käynnistä sekvenssi liidin sivulta.",
            "warning",
        )
    if enrolled["already"]:
        flash(_plural(enrolled["already"], "liidi oli", "liidiä oli") + " jo tässä sekvenssissä.", "info")
    if enrolled["unsubscribed"]:
        flash(
            _plural(enrolled["unsubscribed"], "liidi on", "liidiä on")
            + " perunut viestit, joten sekvenssiä ei käynnistetty niille.",
            "info",
        )


@targets_bp.route("/searches", methods=["POST"])
def save_search_route():
    """Save the filters now in use under a name."""
    organization_id = resolve_organization_id()
    try:
        saved = save_search(organization_id, current_user.id, request.form.get("name"), request.form)
        db.session.commit()
        flash(f"Haku tallennettu: {saved.name}. Saat ilmoituksen, kun siihen osuu uusia kohteita.", "success")
    except SavedSearchError as exc:
        db.session.rollback()
        flash(exc.message, "warning")
    return _back(organization_id)


@targets_bp.route("/searches/<int:search_id>/delete", methods=["POST"])
def delete_search_route(search_id: int):
    organization_id = resolve_organization_id()
    saved = get_saved_search(organization_id, current_user.id, search_id)
    if saved is None:
        abort(404)
    db.session.delete(saved)
    db.session.commit()
    flash("Tallennettu haku poistettu.", "success")
    return redirect(url_for("targets.index", **org_query_suffix(organization_id)))


@targets_bp.route("/searches/<int:search_id>/notify", methods=["POST"])
def toggle_search_notify_route(search_id: int):
    organization_id = resolve_organization_id()
    saved = get_saved_search(organization_id, current_user.id, search_id)
    if saved is None:
        abort(404)
    saved.notify = not saved.notify
    if saved.notify:
        from app.listings.services import _now

        saved.last_notified_at = _now()
    db.session.commit()
    flash(
        f"Ilmoitukset haulle {saved.name}: " + ("päällä." if saved.notify else "pois päältä."),
        "success",
    )
    return _back(organization_id)


@targets_bp.route("/digest", methods=["POST"])
def digest_setting():
    """How often the organization gets the summary of new targets: daily,
    weekly (Mondays) or never."""
    if current_user.role not in ("admin", "superadmin"):
        abort(403)
    from app.tasks.settings import get_organization_settings

    organization_id = resolve_organization_id()
    settings = get_organization_settings(organization_id)
    mode = request.form.get("mode")
    if mode not in (*DIGEST_FREQUENCIES, "off"):
        abort(400)
    settings.targets_digest_enabled = mode != "off"
    if mode != "off":
        settings.targets_digest_frequency = mode
    db.session.commit()
    flash(
        {
            "daily": "Kooste uusista kohteista tulee joka aamu, kun uutta on.",
            "weekly": "Kooste uusista kohteista tulee maanantaisin, kun uutta on.",
            "off": "Kooste uusista kohteista on pois päältä.",
        }[mode],
        "success",
    )
    return _back(organization_id)


@targets_bp.route("/service-area", methods=["POST"])
def service_area():
    """The regions the customer works in, asked once on Kohteet when the
    profiles still cover the whole country."""
    if current_user.role not in ("admin", "superadmin"):
        abort(403)
    from app.core.audit import log_audit

    organization_id = resolve_organization_id()
    regions = form_regions(request.form)
    if not regions:
        flash("Valitse vähintään yksi maakunta tai koko Suomi.", "warning")
        return _back(organization_id)
    try:
        changed = set_service_area(organization_id, regions)
    except SearchProfileServiceError as exc:
        db.session.rollback()
        flash(exc.message, "danger")
        return _back(organization_id)
    log_audit(
        "service_area_chosen",
        user_id=current_user.id,
        organization_id=organization_id,
        target_type="organization",
        target_id=organization_id,
        metadata={"regions": regions, "search_profile_ids": [p.id for p in changed]},
    )
    db.session.commit()
    if regions == [ALL_FINLAND_REGION]:
        flash("Näet kohteet koko Suomesta. Voit rajata alueen myöhemmin asetusten hakuprofiileissa.", "success")
    else:
        flash(f"Toiminta-alue tallennettu: {', '.join(regions)}. Lista päivittyy noin 10 minuutissa.", "success")
    return _back(organization_id)


@targets_bp.route("/dismiss", methods=["POST"])
def dismiss():
    organization_id = resolve_organization_id()
    selected = _selected_ids()
    count = dismiss_targets(organization_id, selected)
    if count:
        flash(_plural(count, "kohde piilotettu", "kohdetta piilotettu") + ".", "success")
        session[_DISMISSED_KEY] = [i for i in selected if str(i).isdigit()][:200]
    else:
        flash("Valitse vähintään yksi kohde.", "warning")
    return _back(organization_id)


@targets_bp.route("/dismiss-reason", methods=["POST"])
def dismiss_reason():
    """Why the targets that were just hidden were hidden (one tap, optional)."""
    organization_id = resolve_organization_id()
    count = set_dismiss_reason(organization_id, request.form.getlist("match_ids"), request.form.get("reason") or "")
    if count:
        flash("Kiitos. Syy on tallennettu.", "success")
    return _back(organization_id)


@targets_bp.route("/restore", methods=["POST"])
def restore():
    organization_id = resolve_organization_id()
    count = restore_targets(organization_id, _selected_ids())
    if count:
        flash(_plural(count, "kohde palautettu", "kohdetta palautettu") + ".", "success")
    return _back(organization_id)
