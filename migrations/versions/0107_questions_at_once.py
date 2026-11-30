"""Keep, for each record a run asks about, the question that is out: several at once."""

import sqlalchemy as sa
from alembic import op

revision = "0107"
down_revision = "0106"
branch_labels = None
depends_on = None


def upgrade():
    # Fresh installations may already have the current ORM schema.
    have = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("choice_reviews")}
    if "claimed_at" not in have:
        op.add_column(
            "choice_reviews", sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True)
        )
    if "held" not in have:
        op.add_column(
            "choice_reviews",
            sa.Column("held", sa.BigInteger(), nullable=False, server_default="0"),
        )
    if "asking" not in have:
        op.add_column("choice_reviews", sa.Column("asking", sa.String(32), nullable=True))


def downgrade():
    op.drop_column("choice_reviews", "asking")
    op.drop_column("choice_reviews", "held")
    op.drop_column("choice_reviews", "claimed_at")
