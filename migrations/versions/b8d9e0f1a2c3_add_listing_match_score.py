"""Add listing_matches.score (Kohteet sort order).

Scores are filled by the scheduler job target_rescore, which also runs once
when the scheduler starts, or at once with `flask rescore-targets`.

Revision ID: b8d9e0f1a2c3
Revises: a7c8d9e0f1b2
"""

import sqlalchemy as sa
from alembic import op

revision = "b8d9e0f1a2c3"
down_revision = "a7c8d9e0f1b2"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("listing_matches") as batch_op:
        batch_op.add_column(sa.Column("score", sa.Integer(), server_default="0", nullable=False))


def downgrade():
    with op.batch_alter_table("listing_matches") as batch_op:
        batch_op.drop_column("score")
