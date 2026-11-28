"""Keep what was carried out for a replacement, batch by batch, to take it back."""

import sqlalchemy as sa
from alembic import op

revision = "0103"
down_revision = "0102"
branch_labels = None
depends_on = None


def upgrade():
    # Fresh installations may already have the current ORM schema.
    have = set(sa.inspect(op.get_bind()).get_table_names())
    if "service_batches" not in have:
        op.create_table(
            "service_batches",
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column(
                "replacement_id",
                sa.Uuid(),
                sa.ForeignKey("service_replacements.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "project_id",
                sa.Uuid(),
                sa.ForeignKey("projects.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("kind", sa.String(8), nullable=False),
            sa.Column("state", sa.String(8), nullable=False),
            sa.Column("decided_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("undone_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index(
            "ix_service_batches_replacement_id", "service_batches", ["replacement_id"]
        )
    if "service_lines" not in have:
        op.create_table(
            "service_lines",
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column(
                "batch_id",
                sa.Uuid(),
                sa.ForeignKey("service_batches.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("kind", sa.String(8), nullable=False),
            sa.Column("record_id", sa.Uuid(), nullable=False),
            sa.Column("title", sa.Text(), nullable=False),
            sa.Column("action", sa.String(8), nullable=False),
            sa.Column("state", sa.String(12), nullable=False),
            sa.Column("before", sa.JSON(), nullable=True),
            sa.Column("after", sa.JSON(), nullable=True),
            sa.Column("reason", sa.Text(), nullable=False),
            sa.Column("detail", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_service_lines_batch_id", "service_lines", ["batch_id"])


def downgrade():
    op.drop_index("ix_service_lines_batch_id", table_name="service_lines")
    op.drop_table("service_lines")
    op.drop_index("ix_service_batches_replacement_id", table_name="service_batches")
    op.drop_table("service_batches")
