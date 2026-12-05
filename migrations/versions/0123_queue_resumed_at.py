"""Keep when a queue was last started or resumed: the failures before it were looked at
by whoever resumed it, and do not pause the queue a second time."""

import sqlalchemy as sa
from alembic import op

revision = "0123"
down_revision = "0122"
branch_labels = None
depends_on = None


def upgrade():
    # Fresh installations may already have the current ORM schema.
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("work_queues")}
    if "resumed_at" not in columns:
        op.add_column(
            "work_queues", sa.Column("resumed_at", sa.DateTime(timezone=True), nullable=True)
        )


def downgrade():
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("work_queues")}
    if "resumed_at" in columns:
        with op.batch_alter_table("work_queues") as batch:
            batch.drop_column("resumed_at")
