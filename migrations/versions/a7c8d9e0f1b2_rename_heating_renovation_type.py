"""Rename renovation type "Lämmitysjärjestelmän remontti" -> "Lämmitystaparemontti".

The heating category was split into Lämmitystaparemontti, Lämmityslaiteasennus and
Lämpöjohtoverkoston vianetsintä / tasapainotus (plus a new Vesikalusteiden uusiminen /
korjaaminen type). Stored profile choices and listing renovations keep working under
the new name; re-run the Analyzer (flask reanalyze-listings) to use the new types.

Revision ID: a7c8d9e0f1b2
Revises: f4a5b6c7d8e9
"""

import json

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "a7c8d9e0f1b2"
down_revision = "f4a5b6c7d8e9"
branch_labels = None
depends_on = None

OLD = "Lämmitysjärjestelmän remontti"
NEW = "Lämmitystaparemontti"

json_type = postgresql.JSONB().with_variant(sa.JSON(), "sqlite")


def _rename(old: str, new: str) -> None:
    bind = op.get_bind()
    bind.execute(
        sa.text("UPDATE listing_renovations SET remonttityyppi = :new WHERE remonttityyppi = :old"),
        {"old": old, "new": new},
    )
    bind.execute(
        sa.text("UPDATE search_profiles SET remonttityyppi = :new WHERE remonttityyppi = :old"),
        {"old": old, "new": new},
    )
    bind.execute(
        sa.text("UPDATE customer_invites SET remonttityyppi = :new WHERE remonttityyppi = :old"),
        {"old": old, "new": new},
    )
    rows = bind.execute(sa.text("SELECT id, remonttityypit FROM search_profiles WHERE remonttityypit IS NOT NULL")).fetchall()
    for profile_id, raw in rows:
        types = json.loads(raw) if isinstance(raw, str) else raw
        if not isinstance(types, list) or old not in types:
            continue
        renamed: list = []
        for t in types:
            t = new if t == old else t
            if t not in renamed:
                renamed.append(t)
        bind.execute(
            sa.text("UPDATE search_profiles SET remonttityypit = :types WHERE id = :id").bindparams(
                sa.bindparam("types", type_=json_type)
            ),
            {"types": renamed, "id": profile_id},
        )


def upgrade():
    _rename(OLD, NEW)


def downgrade():
    _rename(NEW, OLD)
