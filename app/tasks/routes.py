from datetime import datetime, timedelta, timezone

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy.orm import joinedload

from app.core.errors import json_error, json_success, wants_json_response
from app.extensions import db
from app.leads.models import Lead
from app.leads.services import LeadServiceError
from app.leads.permissions import can_assign_to_others, resolve_organization_id
from app.tasks.forms import QuickTaskForm
from app.tasks.models import Task
from app.tasks.models import TASK_PRIORITIES, TASK_TYPES
from app.tasks.services import TaskService, TaskServiceError, get_task_for_org
from app.users.models import User

tasks_bp = Blueprint("tasks", __name__, url_prefix="/tasks")

UI_ROLES = ("superadmin", "admin", "user")


def _require_ui_role():
    if not current_user.is_authenticated:
        abort(401)
    if current_user.role not in UI_ROLES:
        abort(403)


def _org_users(organization_id: int):
    return User.query.filter_by(organization_id=organization_id, is_active=True).order_by(
        User.email
    ).all()


def _org_query_suffix(organization_id: int) -> dict:
    if current_user.is_superadmin():
        return {"organization_id": organization_id}
    return {}


def _to_utc(dt):
    if not dt:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


@tasks_bp.before_request
@login_required
def block_api_client():
    _require_ui_role()


@tasks_bp.route("")
def list_tasks():
    organization_id = resolve_organization_id()
    if can_assign_to_others():
        raw_assigned = request.args.get("assigned_to", str(current_user.id))
        if raw_assigned == "all":
            assigned_filter = None
        else:
            try:
                assigned_filter = int(raw_assigned)
            except (TypeError, ValueError):
                assigned_filter = current_user.id
    else:
        assigned_filter = current_user.id

    # day and week boundaries in Finnish time, compared in UTC
    from zoneinfo import ZoneInfo

    helsinki = ZoneInfo("Europe/Helsinki")
    local_now = datetime.now(helsinki)
    local_today = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    start_today = local_today.astimezone(timezone.utc)
    end_today = (local_today + timedelta(days=1)).astimezone(timezone.utc)
    local_week = local_today - timedelta(days=local_today.weekday())
    start_week = local_week.astimezone(timezone.utc)
    end_week = (local_week + timedelta(days=7)).astimezone(timezone.utc)
    tomorrow = end_today

    open_query = Task.query.filter(
        Task.organization_id == organization_id,
        Task.status.in_(("pending", "in_progress")),
    )
    if assigned_filter is not None:
        open_query = open_query.filter(Task.assigned_to == assigned_filter)
    open_tasks = open_query.options(joinedload(Task.lead)).order_by(Task.due_date.asc()).all()

    overdue_tasks = []
    today_tasks = []
    week_tasks = []
    later_tasks = []
    for task in open_tasks:
        due_date = _to_utc(task.due_date)
        if due_date is None:
            continue
        if due_date < start_today:
            overdue_tasks.append(task)
        elif due_date < end_today:
            today_tasks.append(task)
        elif tomorrow <= due_date < end_week:
            week_tasks.append(task)
        elif due_date >= end_week:
            later_tasks.append(task)

    completed_query = Task.query.filter(
        Task.organization_id == organization_id,
        Task.status == "completed",
    )
    if assigned_filter is not None:
        completed_query = completed_query.filter(Task.assigned_to == assigned_filter)
    completed_tasks = (
        completed_query.options(joinedload(Task.lead))
        .order_by(Task.completed_at.desc(), Task.updated_at.desc())
        .limit(20)
        .all()
    )

    quick_form = QuickTaskForm()
    quick_form.due_date.data = local_now.replace(tzinfo=None, second=0, microsecond=0)

    users = _org_users(organization_id) if can_assign_to_others() else []
    leads = (
        Lead.query.filter_by(organization_id=organization_id)
        .order_by(Lead.updated_at.desc())
        .limit(200)
        .all()
    )
    return render_template(
        "tasks/list.html",
        quick_form=quick_form,
        task_types=TASK_TYPES,
        priorities=TASK_PRIORITIES,
        users=users,
        leads=leads,
        overdue_tasks=overdue_tasks,
        today_tasks=today_tasks,
        week_tasks=week_tasks,
        later_tasks=later_tasks,
        completed_tasks=completed_tasks,
        today_date=local_today.date(),
        week_start=local_week,
        week_end=local_week + timedelta(days=6),
        organization_id=organization_id,
        assigned_filter=assigned_filter,
        can_assign_others=can_assign_to_others(),
        org_query=_org_query_suffix(organization_id),
    )


@tasks_bp.route("", methods=["POST"])
def create_task():
    organization_id = resolve_organization_id()
    if request.is_json:
        payload = request.get_json(silent=True) or {}
        lead_id = payload.get("lead_id")
        raw_due = payload.get("due_date")
        if not raw_due:
            raw_due = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
        task_data = {
            "title": payload.get("title") or "Follow-up",
            "type": payload.get("type") or "follow_up",
            "priority": payload.get("priority") or "normal",
            "due_date": raw_due,
            "assigned_to": payload.get("assigned_to") or current_user.id,
            "description": payload.get("description"),
        }
        try:
            task = TaskService.create(
                task_data,
                organization_id,
                current_user.id,
                lead_id=int(lead_id) if lead_id else None,
                actor_role=current_user.role,
            )
            db.session.commit()
            # sections and shown times in Finnish time, like the list itself
            # (UTC put a task for today 00-02/03 into "overdue" with the wrong hour)
            from zoneinfo import ZoneInfo

            helsinki = ZoneInfo("Europe/Helsinki")
            due = _to_utc(task.due_date)
            due = due.astimezone(helsinki) if due else None
            today = datetime.now(helsinki).replace(hour=0, minute=0, second=0, microsecond=0)
            tomorrow = today + timedelta(days=1)
            week_end = today - timedelta(days=today.weekday()) + timedelta(days=7)
            section = "later"
            if due and due < today:
                section = "overdue"
            elif due and due < tomorrow:
                section = "today"
            elif due and due < week_end:
                section = "week"
            return json_success(
                {
                    "task": {
                        "id": task.id,
                        "title": task.title,
                        "lead_id": task.lead_id,
                        "lead_name": (
                            task.lead.company if task.lead and task.lead.company else (task.lead.display_name if task.lead else "")
                        ),
                        "status": task.status,
                        "priority": task.priority,
                        "due_date": task.due_date.isoformat() if task.due_date else None,
                        "due_time": due.strftime("%H:%M") if due else "",
                        "due_day": due.strftime("%d.%m.") if due else "",
                        "overdue_days": (today - due.replace(hour=0, minute=0, second=0, microsecond=0)).days if due and due < today else 0,
                        "lead_url": (
                            url_for("leads.detail", lead_id=task.lead_id, **_org_query_suffix(organization_id))
                            if task.lead_id
                            else None
                        ),
                        "complete_url": url_for("tasks.complete_task", task_id=task.id, **_org_query_suffix(organization_id)),
                        "section": section,
                    }
                },
                status=201,
            )
        except (TypeError, ValueError):
            db.session.rollback()
            return json_error("validation_error", "Invalid lead_id.", 400)
        except TaskServiceError as exc:
            db.session.rollback()
            return json_error(exc.code, exc.message, 404 if exc.code == "not_found" else 400)
        except LeadServiceError:
            db.session.rollback()
            return json_error("not_found", "Lead not found.", 404)

    quick_form = QuickTaskForm()
    if not quick_form.validate_on_submit():
        flash("Tarkista tehtävän tiedot.", "danger")
        return redirect(url_for("tasks.list_tasks", tab="today", **_org_query_suffix(organization_id)))

    data = quick_form.to_service_data()
    data["assigned_to"] = current_user.id

    try:
        TaskService.create(
            data,
            organization_id,
            current_user.id,
            actor_role=current_user.role,
        )
        db.session.commit()
        flash("Tehtävä luotu.", "success")
    except TaskServiceError as exc:
        db.session.rollback()
        flash(exc.message, "danger")

    return redirect(url_for("tasks.list_tasks", tab="today", **_org_query_suffix(organization_id)))


@tasks_bp.route("/<int:task_id>/edit", methods=["GET", "POST"])
def edit_task(task_id: int):
    """Edit or reschedule a task."""
    from app.tasks.services import get_task_for_org

    organization_id = resolve_organization_id()
    org_query = _org_query_suffix(organization_id)
    try:
        task = get_task_for_org(task_id, organization_id)
    except TaskServiceError:
        abort(404)

    if request.method == "POST":
        data = {
            "title": request.form.get("title"),
            "description": request.form.get("description"),
            "priority": request.form.get("priority") or task.priority,
            "type": request.form.get("type") or task.type,
            "due_date": request.form.get("due_date") or None,
        }
        if can_assign_to_others() and request.form.get("assigned_to"):
            data["assigned_to"] = request.form.get("assigned_to", type=int)
        try:
            TaskService.update(task_id, data, organization_id, current_user)
            db.session.commit()
            flash("Tehtävä tallennettu.", "success")
            return redirect(url_for("tasks.list_tasks", **org_query))
        except TaskServiceError as exc:
            db.session.rollback()
            if exc.code == "forbidden":
                abort(403)
            flash(exc.message, "danger")

    users = (
        User.query.filter_by(organization_id=organization_id, is_active=True)
        .order_by(User.email.asc())
        .all()
    )
    from app.tasks.forms import TASK_PRIORITY_LABELS_FI, TASK_TYPE_LABELS_FI

    return render_template(
        "tasks/edit.html",
        task=task,
        users=users,
        can_assign_others=can_assign_to_others(),
        priority_labels=TASK_PRIORITY_LABELS_FI,
        type_labels=TASK_TYPE_LABELS_FI,
        priorities=TASK_PRIORITIES,
        task_types=TASK_TYPES,
        org_query=org_query,
        organization_id=organization_id,
    )


@tasks_bp.route("/<int:task_id>/delete", methods=["POST"])
def delete_task(task_id: int):
    organization_id = resolve_organization_id()
    try:
        TaskService.delete(task_id, organization_id, current_user)
        db.session.commit()
        flash("Tehtävä poistettu.", "success")
    except TaskServiceError as exc:
        db.session.rollback()
        if exc.code == "not_found":
            abort(404)
        if exc.code == "forbidden":
            abort(403)
        flash(exc.message, "danger")
    return redirect(url_for("tasks.list_tasks", **_org_query_suffix(organization_id)))


@tasks_bp.route("/<int:task_id>/complete", methods=["POST", "PATCH"])
def complete_task(task_id: int):
    organization_id = resolve_organization_id()
    wants_json = request.method == "PATCH" or wants_json_response() or request.is_json
    try:
        TaskService.complete(task_id, organization_id, current_user.id)
        db.session.commit()
        if wants_json:
            return json_success({"task_id": task_id, "status": "completed"})
        flash("Tehtävä merkitty tehdyksi.", "success")
    except TaskServiceError as exc:
        db.session.rollback()
        if wants_json:
            return json_error(exc.code, exc.message, 404 if exc.code == "not_found" else 400)
        flash(exc.message, "danger")

    next_url = request.referrer or url_for("tasks.list_tasks", **_org_query_suffix(organization_id))
    return redirect(next_url)



def _today_helsinki() -> str:
    from zoneinfo import ZoneInfo

    return datetime.now(ZoneInfo("Europe/Helsinki")).date().isoformat()


def _created_proposal(organization_id: int):
    """The draft proposal the last "Pyysi tarjouksen" made (?proposal=<id>), for
    the link on the call list."""
    from app.proposals.models import Proposal

    proposal_id = request.args.get("proposal", type=int)
    if not proposal_id:
        return None
    return Proposal.query.filter_by(id=proposal_id, organization_id=organization_id).first()


@tasks_bp.route("/calls")
def call_list_page():
    """Soittolista: today's and overdue calls in order, one-click outcomes."""
    from app.leads.services import LOST_REASON_LABELS
    from app.tasks.call_list import OUTCOMES, call_list, call_row

    organization_id = resolve_organization_id()
    show_all = can_assign_to_others() and request.args.get("all") == "1"
    data = call_list(organization_id, user_id=None if show_all else current_user.id)
    return render_template(
        "tasks/calls.html",
        rows=[call_row(task) for task in data["due"]],
        upcoming=data["upcoming"],
        outcomes=OUTCOMES,
        lost_reasons=LOST_REASON_LABELS,
        today=_today_helsinki(),
        created_proposal=_created_proposal(organization_id),
        show_all=show_all,
        can_show_all=can_assign_to_others(),
        org_query=_org_query_suffix(organization_id),
    )


@tasks_bp.route("/<int:task_id>/call-outcome", methods=["POST"])
def call_outcome(task_id: int):
    from app.calendar.services import CalendarServiceError
    from app.leads.services import LeadServiceError
    from app.proposals.services import ProposalServiceError
    from app.tasks.call_list import OUTCOMES, _when_label, record_call_outcome

    organization_id = resolve_organization_id()
    outcome = request.form.get("outcome", "")
    done: dict = {}
    try:
        task = get_task_for_org(task_id, organization_id)
        if current_user.role == "user" and task.assigned_to != current_user.id:
            raise TaskServiceError("You can only record your own calls.", "forbidden")
        when = None
        # the date and time fields of the chosen result ("callback_*", "meeting_*")
        day = (request.form.get(f"{outcome}_date") or "").strip()
        clock = (request.form.get(f"{outcome}_time") or "").strip() or "09:00"
        if day:
            from app import helsinki_to_utc

            try:
                when = helsinki_to_utc(datetime.strptime(f"{day} {clock}", "%Y-%m-%d %H:%M"))
            except ValueError:
                raise TaskServiceError("Tarkista päivä ja kellonaika.", "validation_error")
        result = record_call_outcome(
            task_id,
            organization_id,
            user_id=current_user.id,
            outcome=outcome,
            note=request.form.get("note"),
            when=when,
            lost_reason=request.form.get("lost_reason"),
        )
        db.session.commit()
        label = OUTCOMES[outcome]
        if outcome == "no_answer":
            flash(f"{label}. Puhelu siirtyi huomisaamuun.", "info")
        elif outcome == "callback":
            flash(f"Puhelu siirtyi: {_when_label(result['when'])}.", "info")
        elif outcome == "offer":
            flash(f"{label}. Tarjousluonnos luotiin ja tehtävä Tee tarjous lisättiin huomiselle.", "success")
            if result["proposal"] is not None:
                done["proposal"] = result["proposal"].id
        elif outcome == "meeting" and result["event"] is not None:
            flash(f"{label}. Tapaaminen on kalenterissa: {_when_label(result['when'])}.", "success")
        elif outcome == "not_interested" and result["lost"]:
            flash(f"{label}. Liidi merkittiin hävityksi.", "success")
        else:
            flash(f"{label}. Puhelu kirjattiin liidille.", "success")
    except (TaskServiceError, LeadServiceError, CalendarServiceError, ProposalServiceError) as exc:
        db.session.rollback()
        flash(getattr(exc, "message", str(exc)), "danger")
    params = dict(_org_query_suffix(organization_id))
    params.update(done)
    if request.form.get("all") == "1":
        params["all"] = "1"
    return redirect(url_for("tasks.call_list_page", **params))
