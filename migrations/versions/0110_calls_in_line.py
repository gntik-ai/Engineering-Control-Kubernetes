"""Keep when a waiting call last asked for its turn: the line skips one nobody asks for."""

import sqlalchemy as sa
from alembic import op

revision = "0110"
down_revision = "0109"
branch_labels = None
depends_on = None


def upgrade():
    # Fresh installations may already have the current ORM schema.
    have = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("model_calls")}
    if "seen_at" not in have:
        op.add_column(
            "model_calls", sa.Column("seen_at", sa.DateTime(timezone=True), nullable=True)
        )


def downgrade():
    op.drop_column("model_calls", "seen_at")
