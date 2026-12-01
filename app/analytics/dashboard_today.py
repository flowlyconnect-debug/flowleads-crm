"""Daily sales command center — today's priorities and AI worklist."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import exists, func, not_
from sqlalchemy.orm import joinedload

from app.extensions import db
from app.leads.models import Activity, Lead, PipelineStage
from app.leads.services import LeadService, get_default_stage
from app.proposals.models import Proposal
from app.tasks.models import Task

CLOSED_STAGE_NAMES = frozenset(
    {"Won", "Lost", "Closed Won", "Closed Lost", "Voitettu", "Hävitty"}
)
RISK_RECOMMENDATIONS = frozenset(
    {"Ota yhteyttä nyt", "Muistuta tarjouksesta", "Seuraa välittömästi"}
)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _ensure_aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def time_ago_fi(dt: datetime | None, *, now: datetime | None = None) -> str:
    if dt is None:
        return ""
    now = now or _utc_now()
    dt = _ensure_aware(dt)
    seconds = int((now - dt).total_seconds())
    if seconds < 60:
        return "Juuri nyt"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes} min sitten"
    hours = minutes // 60
    if hours < 24:
        return f"{hours}h sitten"
    days = hours // 24
    return f"{days} pv sitten"


def days_since(dt: datetime | None, *, now: datetime | None = None) -> int | None:
    if dt is None:
        return None
    now = now or _utc_now()
    dt = _ensure_aware(dt)
    return max(0, (now - dt).days)


def _active_lead_filter(organization_id: int):
    return (
        Lead.organization_id == organization_id,
        Lead.status == "active",
    )


def _exclude_closed_stages():
    return Lead.stage.has(PipelineStage.name.notin_(CLOSED_STAGE_NAMES))


def _last_activity_at(lead_id: int, organization_id: int) -> datetime | None:
    row = (
        Activity.query.filter_by(lead_id=lead_id, organization_id=organization_id)
        .order_by(Activity.created_at.desc())
        .first()
    )
    return row.created_at if row else None


def _last_activity_map(lead_ids, organization_id: int) -> dict[int, datetime]:
    """{lead id: newest activity time} in one query, for loops over many leads."""
    ids = list(lead_ids)
    if not ids:
        return {}
    rows = (
        db.session.query(Activity.lead_id, func.max(Activity.created_at))
        .filter(Activity.organization_id == organization_id, Activity.lead_id.in_(ids))
        .group_by(Activity.lead_id)
        .all()
    )
    return {lead_id: last for lead_id, last in rows}


_UNKNOWN = object()


def _days_since_contact(lead: Lead, organization_id: int, now: datetime, last=_UNKNOWN) -> int | None:
    """Days since the lead's newest activity (else last_contacted_at). Pass
    `last` from _last_activity_map to skip the per-lead query."""
    if last is _UNKNOWN:
        last = _last_activity_at(lead.id, organization_id)
    if last is None:
        last = lead.last_contacted_at
    return days_since(last, now=now)


def _lead_display_fields(lead: Lead | None) -> dict:
    """Presentation fields so the dashboard can show a worklist item with the
    same name → source/stage → next action order as the other lead views."""
    if lead is None:
        return {}
    stage = lead.stage
    return {
        "lead_id": lead.id,
        "name": lead.display_name,
        "company": lead.company or "",
        "source": lead.source or "",
        "stage": stage.name if stage else "",
        "stage_color": stage.color if stage else None,
        "deal_value": float(lead.deal_value) if lead.deal_value is not None else None,
    }


def _score_badge_label(score: int | None) -> tuple[str, str]:
    if score is not None and score >= 80:
        return "Kuuma", "hot"
    return "Lämmin", "warm"


def _attach_ai_recommendations(leads: list[Lead], organization_id: int, now: datetime) -> None:
    if not leads:
        return
    lead_ids = [lead.id for lead in leads]
    seven_days_ago = now - timedelta(days=7)

    proposal_rows = (
        db.session.query(Proposal.lead_id, db.func.count(Proposal.id))
        .filter(
            Proposal.organization_id == organization_id,
            Proposal.lead_id.in_(lead_ids),
        )
        .group_by(Proposal.lead_id)
        .all()
    )
    proposals_count_by_lead = {int(lid): int(cnt) for lid, cnt in proposal_rows if lid}

    old_unviewed_rows = (
        db.session.query(Proposal.lead_id)
        .filter(
            Proposal.organization_id == organization_id,
            Proposal.lead_id.in_(lead_ids),
            Proposal.status == "sent",
            Proposal.sent_at.isnot(None),
            Proposal.sent_at <= seven_days_ago,
        )
        .distinct()
        .all()
    )
    old_unviewed_lead_ids = {int(lid) for (lid,) in old_unviewed_rows if lid}

    heavily_viewed_rows = (
        db.session.query(Proposal.lead_id)
        .filter(
            Proposal.organization_id == organization_id,
            Proposal.lead_id.in_(lead_ids),
            Proposal.opened_count >= 3,
        )
        .distinct()
        .all()
    )
    heavily_viewed_lead_ids = {int(lid) for (lid,) in heavily_viewed_rows if lid}

    for lead in leads:
        lead.ai_recommendation = LeadService._pipeline_ai_recommendation(
            lead,
            now=now,
            has_any_proposal=proposals_count_by_lead.get(lead.id, 0) > 0,
            has_old_unviewed_proposal=lead.id in old_unviewed_lead_ids,
            has_heavily_viewed_proposal=lead.id in heavily_viewed_lead_ids,
        )


def _format_recommendation(lead: Lead, text: str, organization_id: int, now: datetime) -> str:
    if text == "Ota yhteyttä nyt":
        contact_days = _days_since_contact(lead, organization_id, now)
        if contact_days is not None and contact_days > 0:
            return f"Ota yhteyttä — {contact_days} pv hiljaa"
    return text


def _recommendation_type(text: str) -> str:
    if text in RISK_RECOMMENDATIONS or "hiljaa" in text.lower():
        return "risk"
    return "opportunity"


class DashboardTodayService:
    @staticmethod
    def get_dashboard_metrics(organization_id: int, user_id: int | None = None) -> dict:
        """`user_id`: count that user's tasks, like the Tasks page does (the
        platform superadmin passes None and sees the whole organization)."""
        now = _utc_now()
        window_start = now - timedelta(days=7)
        prev_window_start = window_start - timedelta(days=7)

        new_leads_7d = (
            Lead.query.filter(
                Lead.organization_id == organization_id,
                Lead.created_at >= window_start,
            )
            .with_entities(db.func.count(Lead.id))
            .scalar()
            or 0
        )
        previous_new_leads_7d = (
            Lead.query.filter(
                Lead.organization_id == organization_id,
                Lead.created_at >= prev_window_start,
                Lead.created_at < window_start,
            )
            .with_entities(db.func.count(Lead.id))
            .scalar()
            or 0
        )

        hot_leads = (
            Lead.query.filter(
                *_active_lead_filter(organization_id),
                Lead.score.isnot(None),
                Lead.score >= 70,
                _exclude_closed_stages(),
            )
            .with_entities(db.func.count(Lead.id))
            .scalar()
            or 0
        )

        from app.tasks.services import _end_of_day, _start_of_day

        own = [Task.assigned_to == user_id] if user_id else []
        tasks_today = (
            Task.query.filter(
                Task.organization_id == organization_id,
                Task.status.in_(("pending", "in_progress")),
                Task.due_date >= _start_of_day(now),
                Task.due_date <= _end_of_day(now),
                *own,
            )
            .with_entities(db.func.count(Task.id))
            .scalar()
            or 0
        )
        overdue_tasks = (
            Task.query.filter(
                Task.organization_id == organization_id,
                Task.status.in_(("pending", "in_progress")),
                Task.due_date < now,
                *own,
            )
            .with_entities(db.func.count(Task.id))
            .scalar()
            or 0
        )

        pipeline_value_raw = (
            Lead.query.filter(
                *_active_lead_filter(organization_id),
                _exclude_closed_stages(),
            )
            .with_entities(db.func.sum(Lead.deal_value))
            .scalar()
        )
        pipeline_value = float(pipeline_value_raw) if pipeline_value_raw is not None else None

        delta_pct = 0
        if previous_new_leads_7d > 0:
            delta_pct = round(
                ((new_leads_7d - previous_new_leads_7d) / previous_new_leads_7d) * 100
            )
        elif new_leads_7d > 0:
            delta_pct = 100

        return {
            "new_leads_7d": int(new_leads_7d),
            "new_leads_delta_pct": int(delta_pct),
            "new_leads_prev_7d": int(previous_new_leads_7d),
            "hot_leads": int(hot_leads),
            "tasks_today": int(tasks_today),
            "overdue_tasks": int(overdue_tasks),
            "pipeline_value": pipeline_value,
        }

    @staticmethod
    def get_today_data(organization_id: int, user_id: int | None = None) -> dict:
        now = _utc_now()
        hot_leads = DashboardTodayService._get_hot_leads(organization_id, now)
        overdue_tasks = DashboardTodayService._get_overdue_tasks(organization_id, now, user_id)
        unprocessed_leads = DashboardTodayService._get_unprocessed_leads(organization_id, now)
        ai_recommendations = DashboardTodayService._get_ai_recommendations(organization_id, now)
        return {
            "hot_leads": hot_leads,
            "overdue_tasks": overdue_tasks,
            "unprocessed_leads": unprocessed_leads,
            "ai_recommendations": ai_recommendations,
        }

    @staticmethod
    def _get_hot_leads(organization_id: int, now: datetime) -> list[dict]:
        rows = (
            Lead.query.options(joinedload(Lead.stage))
            .filter(
                *_active_lead_filter(organization_id),
                Lead.score.isnot(None),
                Lead.score >= 70,
                _exclude_closed_stages(),
            )
            .order_by(Lead.score.desc())
            .limit(3)
            .all()
        )
        result = []
        for lead in rows:
            contact_days = _days_since_contact(lead, organization_id, now)
            result.append(
                {
                    "id": lead.id,
                    "name": lead.display_name,
                    "company": lead.company or "",
                    "score": lead.score,
                    "score_label": _score_badge_label(lead.score)[0],
                    "score_tier": _score_badge_label(lead.score)[1],
                    "days_since_contact": contact_days,
                    "url": f"/leads/{lead.id}",
                }
            )
        return result

    @staticmethod
    def _get_overdue_tasks(organization_id: int, now: datetime, user_id: int | None = None) -> list[dict]:
        rows = (
            Task.query.options(joinedload(Task.lead))
            .filter(
                Task.organization_id == organization_id,
                Task.status.in_(("pending", "in_progress")),
                Task.due_date < now,
                *([Task.assigned_to == user_id] if user_id else []),
            )
            .order_by(Task.due_date.asc())
            .limit(5)
            .all()
        )
        result = []
        for task in rows:
            due = _ensure_aware(task.due_date)
            days_overdue = days_since(due, now=now) if due else 0
            lead = task.lead
            result.append(
                {
                    "id": task.id,
                    "lead_name": lead.display_name if lead else "—",
                    "title": task.title,
                    "days_overdue": days_overdue or 0,
                    "lead_url": f"/leads/{lead.id}" if lead else None,
                    "complete_url": f"/tasks/{task.id}/complete",
                }
            )
        return result

    @staticmethod
    def _get_unprocessed_leads(organization_id: int, now: datetime) -> list[dict]:
        default_stage = get_default_stage(organization_id)
        seven_days_ago = now - timedelta(days=7)
        has_activity = exists().where(
            Activity.lead_id == Lead.id,
            Activity.organization_id == organization_id,
        )

        rows = (
            Lead.query.filter(
                Lead.organization_id == organization_id,
                Lead.status == "active",
                Lead.stage_id == default_stage.id,
                Lead.created_at >= seven_days_ago,
                not_(has_activity),
            )
            .order_by(Lead.created_at.desc())
            .limit(5)
            .all()
        )
        return [
            {
                "id": lead.id,
                "name": lead.display_name,
                "company": lead.company or "",
                "created_at_relative": time_ago_fi(lead.created_at, now=now),
                "source": lead.source or "",
                "url": f"/leads/{lead.id}",
            }
            for lead in rows
        ]

    @staticmethod
    def _get_ai_recommendations(organization_id: int, now: datetime) -> list[dict]:
        rows = (
            Lead.query.options(joinedload(Lead.stage))
            .filter(
                *_active_lead_filter(organization_id),
                _exclude_closed_stages(),
            )
            .order_by(Lead.score.desc().nullslast())
            .limit(50)
            .all()
        )
        _attach_ai_recommendations(rows, organization_id, now)

        result = []
        for lead in rows:
            rec = getattr(lead, "ai_recommendation", None)
            if not rec:
                continue
            formatted = _format_recommendation(lead, rec, organization_id, now)
            result.append(
                {
                    "id": lead.id,
                    "name": lead.display_name,
                    "company": lead.company or "",
                    "recommendation": formatted,
                    "type": _recommendation_type(formatted),
                    "url": f"/leads/{lead.id}",
                }
            )
            if len(result) >= 4:
                break
        return result

    @staticmethod
    def get_ai_worklist(organization_id: int) -> list[dict]:
        now = _utc_now()
        ranked: list[tuple[int, datetime, dict]] = []
        seen_lead_ids: set[int] = set()

        overdue_tasks = (
            Task.query.options(joinedload(Task.lead))
            .filter(
                Task.organization_id == organization_id,
                Task.status.in_(("pending", "in_progress")),
                Task.due_date < now,
            )
            .order_by(Task.due_date.asc())
            .all()
        )
        for task in overdue_tasks:
            due = _ensure_aware(task.due_date)
            days_overdue = days_since(due, now=now) or 0
            if days_overdue <= 2:
                continue
            lead = task.lead
            lead_name = lead.display_name if lead else "liidille"
            company = f" ({lead.company})" if lead and lead.company else ""
            ranked.append(
                (
                    1,
                    due or now,
                    {
                        "kind": "overdue_task",
                        "action_text": f"Lähetä follow-up {lead_name}{company}",
                        "reason": f"Follow-up tehtävä myöhässä {days_overdue} pv",
                        "url": f"/leads/{lead.id}" if lead else "/tasks",
                        **_lead_display_fields(lead),
                    },
                )
            )
            if lead:
                seen_lead_ids.add(lead.id)

        default_stage = get_default_stage(organization_id)
        has_non_created_activity = (
            db.session.query(Activity.lead_id.label("lead_id"))
            .filter(
                Activity.organization_id == organization_id,
                Activity.type != "created",
            )
            .subquery()
        )
        new_cutoff = now - timedelta(hours=24)
        new_unprocessed = (
            Lead.query.filter(
                Lead.organization_id == organization_id,
                Lead.status == "active",
                Lead.stage_id == default_stage.id,
                Lead.created_at >= new_cutoff,
                ~Lead.id.in_(db.session.query(has_non_created_activity.c.lead_id)),
            )
            .order_by(Lead.created_at.desc())
            .all()
        )

        active_leads = (
            Lead.query.options(joinedload(Lead.stage))
            .filter(
                *_active_lead_filter(organization_id),
                _exclude_closed_stages(),
            )
            .all()
        )
        last_activity = _last_activity_map((lead.id for lead in active_leads), organization_id)
        for lead in active_leads:
            if lead.id in seen_lead_ids:
                continue
            contact_days = _days_since_contact(lead, organization_id, now, last_activity.get(lead.id))
            if contact_days is None:
                contact_days = max(0, (now - _ensure_aware(lead.created_at)).days)

            if lead.score is not None and lead.score >= 70 and contact_days > 7:
                company = f" ({lead.company})" if lead.company else ""
                ranked.append(
                    (
                        2,
                        _ensure_aware(lead.updated_at) or now,
                        {
                            "kind": "hot_lead_no_contact",
                            "action_text": f"Soita {lead.display_name}{company}",
                            "reason": f"Ei kontaktia {contact_days} pv, score {lead.score}",
                            "url": f"/leads/{lead.id}",
                            **_lead_display_fields(lead),
                        },
                    )
                )
                seen_lead_ids.add(lead.id)
                continue

            if lead.score is not None and 60 <= lead.score < 70 and contact_days > 14:
                company = f" ({lead.company})" if lead.company else ""
                ranked.append(
                    (
                        4,
                        _ensure_aware(lead.updated_at) or now,
                        {
                            "kind": "warm_lead_no_contact",
                            "action_text": f"Käy läpi {lead.display_name}{company}",
                            "reason": f"Ei kontaktia {contact_days} pv, score {lead.score}",
                            "url": f"/leads/{lead.id}",
                            **_lead_display_fields(lead),
                        },
                    )
                )
                seen_lead_ids.add(lead.id)

        for lead in new_unprocessed:
            if lead.id in seen_lead_ids:
                continue
            company = f" ({lead.company})" if lead.company else ""
            ranked.append(
                (
                    3,
                    _ensure_aware(lead.created_at) or now,
                    {
                        "kind": "new_unprocessed_lead",
                        "action_text": f"Soita {lead.display_name}{company}",
                        "reason": "Uusi liidi, ei kontaktia",
                        "url": f"/leads/{lead.id}",
                        **_lead_display_fields(lead),
                    },
                )
            )

        ranked.sort(key=lambda item: (item[0], item[1]))
        return [item[2] for item in ranked[:5]]
