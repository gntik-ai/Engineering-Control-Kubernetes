"""Keep where a version of the supervisor's definition stands, and its written cases."""

import sqlalchemy as sa
from alembic import op

revision = "0112"
down_revision = "0111"
branch_labels = None
depends_on = None


def upgrade():
    # Fresh installations may already have the current ORM schema.
    bind = op.get_bind()
    columns = {c["name"] for c in sa.inspect(bind).get_columns("supervisor_definitions")}
    if "state" not in columns:
        op.add_column(
            "supervisor_definitions", sa.Column("state", sa.String(16), nullable=True)
        )
    if "forced_at" not in columns:
        op.add_column(
            "supervisor_definitions",
            sa.Column("forced_at", sa.DateTime(timezone=True), nullable=True),
        )
    if "supervisor_case_runs" in sa.inspect(bind).get_table_names():
        return
    op.create_table(
        "supervisor_case_runs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("case", sa.String(40), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=True),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column("trace", sa.JSON(), nullable=True),
        sa.Column("reply", sa.Text(), nullable=True),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("version", "case", name="uq_supervisor_case_runs"),
    )
    op.create_index("ix_supervisor_case_runs_version", "supervisor_case_runs", ["version"])
    op.create_index("ix_supervisor_case_runs_run_id", "supervisor_case_runs", ["run_id"])


def downgrade():
    op.drop_table("supervisor_case_runs")
    op.drop_column("supervisor_definitions", "forced_at")
    op.drop_column("supervisor_definitions", "state")
