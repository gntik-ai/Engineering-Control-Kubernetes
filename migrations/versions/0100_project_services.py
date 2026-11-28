"""Keep the services a project has, and which of them a connected project replaces."""

import sqlalchemy as sa
from alembic import op

revision = "0100"
down_revision = "0099"
branch_labels = None
depends_on = None


def upgrade():
    # Fresh installations may already have the current ORM schema.
    have = set(sa.inspect(op.get_bind()).get_table_names())
    if "project_services" not in have:
        op.create_table(
            "project_services",
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column(
                "project_id",
                sa.Uuid(),
                sa.ForeignKey("projects.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("name", sa.String(80), nullable=False),
            sa.Column("kind", sa.String(12), nullable=False, server_default="platform"),
            sa.Column("aliases", sa.JSON(), nullable=False),
            sa.Column("paths", sa.JSON(), nullable=False),
            sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("dismissed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("retired_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint("project_id", "name", name="uq_project_services_name"),
        )
        op.create_index("ix_project_services_project_id", "project_services", ["project_id"])
    if "service_replacements" not in have:
        op.create_table(
            "service_replacements",
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column(
                "connection_id",
                sa.Uuid(),
                sa.ForeignKey("project_connections.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "service_id",
                sa.Uuid(),
                sa.ForeignKey("project_services.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("by_project_id", sa.Uuid(), sa.ForeignKey("projects.id"), nullable=False),
            sa.Column("by_service", sa.String(80), nullable=True),
            sa.Column("extent", sa.String(8), nullable=False, server_default="all"),
            sa.Column("capabilities", sa.Text(), nullable=False, server_default=""),
            sa.Column("stage", sa.String(12), nullable=False, server_default="planned"),
            sa.Column("cutover_on", sa.Date(), nullable=True),
            sa.Column("note", sa.Text(), nullable=False, server_default=""),
            sa.Column("withdrawn_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index(
            "ix_service_replacements_connection_id", "service_replacements", ["connection_id"]
        )
        op.create_index(
            "ix_service_replacements_service_id", "service_replacements", ["service_id"]
        )


def downgrade():
    op.drop_index("ix_service_replacements_service_id", table_name="service_replacements")
    op.drop_index("ix_service_replacements_connection_id", table_name="service_replacements")
    op.drop_table("service_replacements")
    op.drop_index("ix_project_services_project_id", table_name="project_services")
    op.drop_table("project_services")
