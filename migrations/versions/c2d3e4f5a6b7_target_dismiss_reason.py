"""Why a target was hidden.

* listing_matches.dismiss_reason: the reason the customer picked after hiding
  a target on Kohteet (app/listings/target_services.py::DISMISS_REASONS).

Revision ID: c2d3e4f5a6b7
Revises: b1c2d3e4f5a6
"""

import sqlalchemy as sa
from alembic import op

revision = "c2d3e4f5a6b7"
down_revision = "b1c2d3e4f5a6"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("listing_matches", sa.Column("dismiss_reason", sa.String(length=30), nullable=True))


def downgrade():
    with op.batch_alter_table("listing_matches") as batch_op:
        batch_op.drop_column("dismiss_reason")
