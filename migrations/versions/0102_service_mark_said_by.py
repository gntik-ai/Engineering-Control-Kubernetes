"""Keep who said what a record is to a service being replaced: you, or two models."""

import sqlalchemy as sa
from alembic import op

revision = "0102"
down_revision = "0101"
branch_labels = None
depends_on = None


def upgrade():
    # Fresh installations may already have the current ORM schema.
    have = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("service_marks")}
    if "said_by" not in have:
        op.add_column(
            "service_marks",
            sa.Column("said_by", sa.String(8), nullable=False, server_default="you"),
        )


def downgrade():
    with op.batch_alter_table("service_marks") as batch:
        batch.drop_column("said_by")
