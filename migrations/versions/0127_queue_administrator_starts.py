"""A queue the supervisor drafted where the administrator said they start it: its own
turn does not start it, and its start waits for the administrator."""

import sqlalchemy as sa
from alembic import op

revision = "0127"
down_revision = "0126"
branch_labels = None
depends_on = None


def upgrade():
    # Fresh installations may already have the current ORM schema.
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("work_queues")}
    if "administrator_starts" not in columns:
        op.add_column(
            "work_queues",
            sa.Column(
                "administrator_starts", sa.Boolean(), nullable=False, server_default=sa.false()
            ),
        )


def downgrade():
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("work_queues")}
    if "administrator_starts" in columns:
        with op.batch_alter_table("work_queues") as batch:
            batch.drop_column("administrator_starts")
