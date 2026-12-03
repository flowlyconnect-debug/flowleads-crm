"""Profile timing window default: no change to existing profiles.

New profiles (onboarding, invites) get the default window
(app/search/constants.py::DEFAULT_TIMING_YEARS). Existing customer profiles
keep exactly what they have: a profile without a window still shows renovations
of any year, so no customer's Kohteet list narrows on deploy. A window can be
set per profile on the Hakuprofiilit page.

Kept as a revision so the chain stays the same for databases that already ran
the earlier version of it.

Revision ID: a0b1c2d3e4f5
Revises: f9a0b1c2d3e4
"""

revision = "a0b1c2d3e4f5"
down_revision = "f9a0b1c2d3e4"
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
