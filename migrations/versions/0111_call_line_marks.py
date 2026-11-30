"""Keep what the administrator said of a run's place in the line: in front, or held."""

import sqlalchemy as sa
from alembic import op

revision = "0111"
down_revision = "0110"
branch_labels = None
depends_on = None


def upgrade():
    # Fresh installations may already have the current ORM schema.
    if "model_call_marks" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "model_call_marks",
        sa.Column("run_id", sa.Uuid(), primary_key=True),
        sa.Column("mark", sa.String(8), nullable=False),
        sa.Column("marked_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade():
    op.drop_table("model_call_marks")
