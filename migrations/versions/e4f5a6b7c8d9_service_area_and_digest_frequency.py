"""Service area choice and digest frequency.

* organization_settings.service_area_chosen_at: when the customer (or a
  superadmin for them) last said where they work. NULL = never asked, so
  Kohteet asks once.
* organization_settings.targets_digest_frequency: "daily" or "weekly".

Revision ID: e4f5a6b7c8d9
Revises: d3e4f5a6b7c8
"""

import sqlalchemy as sa
from alembic import op

revision = "e4f5a6b7c8d9"
down_revision = "d3e4f5a6b7c8"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "organization_settings",
        sa.Column("service_area_chosen_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "organization_settings",
        sa.Column("targets_digest_frequency", sa.String(length=10), server_default="daily", nullable=False),
    )


def downgrade():
    with op.batch_alter_table("organization_settings") as batch_op:
        batch_op.drop_column("targets_digest_frequency")
        batch_op.drop_column("service_area_chosen_at")
