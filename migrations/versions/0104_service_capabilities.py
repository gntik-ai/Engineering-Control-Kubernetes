"""Keep what a service that is being replaced does, and the steps of its migration."""

import sqlalchemy as sa
from alembic import op

revision = "0104"
down_revision = "0103"
branch_labels = None
depends_on = None


def upgrade():
    # Fresh installations may already have the current ORM schema.
    if "service_capabilities" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "service_capabilities",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "replacement_id",
            sa.Uuid(),
            sa.ForeignKey("service_replacements.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("source", sa.String(8), nullable=False),
        sa.Column("state", sa.String(12), nullable=False),
        sa.Column("quote", sa.Text(), nullable=True),
        sa.Column("record_project", sa.Uuid(), nullable=True),
        sa.Column("record_kind", sa.String(8), nullable=True),
        sa.Column("record_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_service_capabilities_replacement_id", "service_capabilities", ["replacement_id"]
    )


def downgrade():
    op.drop_index("ix_service_capabilities_replacement_id", table_name="service_capabilities")
    op.drop_table("service_capabilities")
