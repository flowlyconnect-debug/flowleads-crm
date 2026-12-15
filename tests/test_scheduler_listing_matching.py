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


def test_scheduler_frees_memory_after_each_job(app):
    """The 512 MB scheduler worker was OOM-killed every 6-10 h: fewer pool
    threads, a late job is run instead of skipped, and memory is released
    after every job."""
    import app.scheduler as sched

    previous = sched._scheduler
    sched._scheduler = None
    try:
        scheduler = sched.create_scheduler(app)
        assert scheduler._executors["default"]._pool._max_workers == 4
        assert scheduler._job_defaults["misfire_grace_time"] == 300
        assert any(listener[0] is sched._release_memory for listener in scheduler._listeners)
        sched._release_memory()  # no-op off glibc, must not raise
    finally:
        sched._scheduler = previous
