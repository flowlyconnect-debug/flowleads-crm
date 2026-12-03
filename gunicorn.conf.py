"""Gunicorn settings read automatically from the working directory.

The Render start command (render.yaml / dashboard) passes --workers and
--timeout; this file adds threads, so one slow request (an OpenAI call, a
webhook, a bulk transfer) no longer takes half of the two workers. Kept in a
file so that it applies without editing the start command in the dashboard.
"""

import os

worker_class = "gthread"
threads = int(os.environ.get("GUNICORN_THREADS", "4"))
