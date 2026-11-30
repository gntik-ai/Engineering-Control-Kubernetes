"""Keep what type of work a queue holds, and who said what type an issue is."""

import sqlalchemy as sa
from alembic import op

revision = "0108"
down_revision = "0107"
branch_labels = None
depends_on = None


def upgrade():
    # Fresh installations may already have the current ORM schema.
    bind = op.get_bind()
    queues = {c["name"] for c in sa.inspect(bind).get_columns("work_queues")}
    if "kind" not in queues:
        op.add_column("work_queues", sa.Column("kind", sa.String(16), nullable=True))
    items = {c["name"] for c in sa.inspect(bind).get_columns("backlog_items")}
    if "type_by" not in items:
        op.add_column("backlog_items", sa.Column("type_by", sa.String(16), nullable=True))
    if "type_at" not in items:
        op.add_column(
            "backlog_items", sa.Column("type_at", sa.DateTime(timezone=True), nullable=True)
        )


def downgrade():
    op.drop_column("backlog_items", "type_at")
    op.drop_column("backlog_items", "type_by")
    op.drop_column("work_queues", "kind")
