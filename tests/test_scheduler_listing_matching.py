"""The listing_matching scheduler job: the text-type backfill runs once per
scheduler start, not on every 10-minute run (its ILIKE prefilter re-read the
same listings forever and loaded the 0.1-CPU production database)."""

from unittest import mock

from app.scheduler import register_scheduler_jobs


class _FakeScheduler:
    def __init__(self):
        self.jobs = {}

    def add_job(self, func, *args, id=None, **kwargs):
        self.jobs[id] = func


def test_text_type_backfill_runs_once_per_scheduler_start(app):
    scheduler = _FakeScheduler()
    register_scheduler_jobs(scheduler, app)
    run = scheduler.jobs["listing_matching"]

    with mock.patch("app.listings.text_types.backfill_text_types", return_value=0) as backfill:
        run()
        run()
        run()

    assert backfill.call_count == 1
