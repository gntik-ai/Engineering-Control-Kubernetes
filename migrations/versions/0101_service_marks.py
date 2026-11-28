"""Keep what each record is to a service that is being replaced, and which bugs go on."""

import sqlalchemy as sa
from alembic import op

revision = "0101"
down_revision = "0100"
branch_labels = None
depends_on = None


def upgrade():
    # Fresh installations may already have the current ORM schema.
    bind = op.get_bind()
    have = {c["name"] for c in sa.inspect(bind).get_columns("service_replacements")}
    if "bug_severities" not in have:
        op.add_column("service_replacements", sa.Column("bug_severities", sa.JSON(), nullable=True))
    if "service_marks" not in sa.inspect(bind).get_table_names():
        op.create_table(
            "service_marks",
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column(
                "replacement_id",
                sa.Uuid(),
                sa.ForeignKey("service_replacements.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("kind", sa.String(8), nullable=False),
            sa.Column("record_id", sa.Uuid(), nullable=False),
            sa.Column("mark", sa.String(8), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint(
                "replacement_id", "kind", "record_id", name="uq_service_marks_record"
            ),
        )
        op.create_index("ix_service_marks_replacement_id", "service_marks", ["replacement_id"])


def downgrade():
    op.drop_index("ix_service_marks_replacement_id", table_name="service_marks")
    op.drop_table("service_marks")
    with op.batch_alter_table("service_replacements") as batch:
        batch.drop_column("bug_severities")
