"""Keep what a call holds of the review allowance when it is sent, and the switch that
empties the line."""

import sqlalchemy as sa
from alembic import op

revision = "0115"
down_revision = "0114"
branch_labels = None
depends_on = None

CALL = (
    ("hold", sa.BigInteger()),
    ("held", sa.BigInteger()),
    ("hold_key", sa.Uuid()),
)


def upgrade():
    # Fresh installations may already have the current ORM schema.
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    there = {c["name"] for c in inspector.get_columns("model_calls")}
    for name, kind in CALL:
        if name not in there:
            op.add_column("model_calls", sa.Column(name, kind, nullable=True))
    if "ix_model_calls_hold_key" not in {i["name"] for i in inspector.get_indexes("model_calls")}:
        op.create_index("ix_model_calls_hold_key", "model_calls", ["hold_key"])
    if not inspector.has_table("model_line"):
        op.create_table(
            "model_line",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("draining", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("since", sa.DateTime(timezone=True), nullable=True),
        )


def downgrade():
    op.drop_table("model_line")
    op.drop_index("ix_model_calls_hold_key", table_name="model_calls")
    for name, _kind in reversed(CALL):
        op.drop_column("model_calls", name)
