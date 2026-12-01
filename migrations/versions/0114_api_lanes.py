"""Keep how wide an API account's lane is, the lanes of single models, and what a call
that was sent back or is out holds in the line."""

import sqlalchemy as sa
from alembic import op

revision = "0114"
down_revision = "0113"
branch_labels = None
depends_on = None

ACCOUNT = (
    ("questions_at_once", sa.Integer()),
    ("model_lanes", sa.JSON()),
)
CALL = (
    ("returned_at", sa.DateTime(timezone=True)),
    ("held_until", sa.DateTime(timezone=True)),
)


def upgrade():
    # Fresh installations may already have the current ORM schema.
    bind = op.get_bind()
    for table, columns in (("provider_accounts", ACCOUNT), ("model_calls", CALL)):
        there = {c["name"] for c in sa.inspect(bind).get_columns(table)}
        for name, kind in columns:
            if name not in there:
                op.add_column(table, sa.Column(name, kind, nullable=True))


def downgrade():
    for table, columns in (("model_calls", CALL), ("provider_accounts", ACCOUNT)):
        for name, _kind in reversed(columns):
            op.drop_column(table, name)
