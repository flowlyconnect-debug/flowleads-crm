"""City-specific numbers of a property management office.

* property_manager_branches: a chain's unit in one city (Oiva Isännöinti in
  Rauma, in Helsinki ...). Listings of the office in that city get the unit's
  number; other cities fall back to the office's own number, when it has one
  (app/listings/contacts.py).

Revision ID: d3e4f5a6b7c8
Revises: c2d3e4f5a6b7
"""

import sqlalchemy as sa
from alembic import op

revision = "d3e4f5a6b7c8"
down_revision = "c2d3e4f5a6b7"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "property_manager_branches",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("office_id", sa.Integer(), sa.ForeignKey("property_manager_offices.id", ondelete="CASCADE"), nullable=False),
        sa.Column("city_key", sa.String(length=100), nullable=False),
        sa.Column("city", sa.String(length=100), nullable=False),
        sa.Column("puhelin", sa.String(length=50), nullable=True),
        sa.Column("email", sa.String(length=255), nullable=True),
        sa.Column("source", sa.String(length=50), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("office_id", "city_key", name="uq_property_manager_branch_office_city"),
    )
    op.create_index("ix_property_manager_branches_office_id", "property_manager_branches", ["office_id"])


def downgrade():
    op.drop_index("ix_property_manager_branches_office_id", table_name="property_manager_branches")
    op.drop_table("property_manager_branches")
