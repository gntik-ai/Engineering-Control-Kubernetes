"""Keep what happens to a run as it happens, for the supervisor that follows it, and what
was changed for one run while it ran."""

import sqlalchemy as sa
from alembic import op

revision = "0120"
down_revision = "0119"
branch_labels = None
depends_on = None


def upgrade():
    # Fresh installations may already have the current ORM schema.
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("run_events"):
        op.create_table(
            "run_events",
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column(
                "run_id",
                sa.Uuid(),
                sa.ForeignKey("sandbox_runs.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("kind", sa.String(16), nullable=False),
            sa.Column("step", sa.String(40), nullable=True),
            sa.Column("position", sa.Integer(), nullable=True),
            sa.Column("task", sa.String(40), nullable=True),
            sa.Column("stage", sa.String(1), nullable=True),
            sa.Column("state", sa.String(20), nullable=True),
            sa.Column("outcome", sa.String(40), nullable=True),
            sa.Column("detail", sa.String(600), nullable=True),
            sa.Column("facts", sa.JSON(), nullable=False),
            sa.Column("weighed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_run_events_run_id", "run_events", ["run_id"])
        op.create_index("ix_run_events_weighed_at", "run_events", ["weighed_at"])
    if not inspector.has_table("run_amendments"):
        op.create_table(
            "run_amendments",
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column(
                "run_id",
                sa.Uuid(),
                sa.ForeignKey("sandbox_runs.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("kind", sa.String(16), nullable=False),
            sa.Column("step", sa.String(40), nullable=True),
            sa.Column("about", sa.Integer(), nullable=True),
            sa.Column("text", sa.Text(), nullable=False),
            sa.Column("by", sa.String(16), nullable=False),
            sa.Column("why", sa.String(600), nullable=True),
            sa.Column("used_position", sa.Integer(), nullable=True),
            sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("taken_back_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_run_amendments_run_id", "run_amendments", ["run_id"])


def downgrade():
    op.drop_index("ix_run_amendments_run_id", table_name="run_amendments")
    op.drop_table("run_amendments")
    op.drop_index("ix_run_events_weighed_at", table_name="run_events")
    op.drop_index("ix_run_events_run_id", table_name="run_events")
    op.drop_table("run_events")
