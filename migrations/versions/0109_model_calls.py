"""Keep a ticket for every call to a model: who asked, whom, when it was sent and came back."""

import sqlalchemy as sa
from alembic import op

revision = "0109"
down_revision = "0108"
branch_labels = None
depends_on = None


def upgrade():
    # Fresh installations may already have the current ORM schema.
    if "model_calls" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "model_calls",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("door", sa.String(12), nullable=False),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("model", sa.String(200), nullable=False, server_default=""),
        sa.Column("account_id", sa.Uuid(), nullable=True),
        sa.Column("state", sa.String(12), nullable=False),
        sa.Column("klass", sa.String(12), nullable=True),
        sa.Column("workflow", sa.String(64), nullable=False, server_default=""),
        sa.Column("project_id", sa.Uuid(), nullable=True),
        sa.Column("run_id", sa.Uuid(), nullable=True),
        sa.Column("step_id", sa.Uuid(), nullable=True),
        sa.Column("about", sa.String(300), nullable=False, server_default=""),
        sa.Column("joined_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("outcome", sa.String(40), nullable=False, server_default=""),
        sa.Column("tokens", sa.BigInteger(), nullable=True),
    )
    op.create_index("ix_model_calls_state", "model_calls", ["state"])
    op.create_index("ix_model_calls_joined_at", "model_calls", ["joined_at"])
    op.create_index("ix_model_calls_step_id", "model_calls", ["step_id"])
    op.create_index("ix_model_calls_run_id", "model_calls", ["run_id"])


def downgrade():
    op.drop_table("model_calls")
