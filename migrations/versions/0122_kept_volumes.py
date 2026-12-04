"""Keep the volume of a run that failed for a while, so that the run can be taken up again
where it failed, and keep for a project what its runs' sandboxes were given."""

import sqlalchemy as sa
from alembic import op

revision = "0122"
down_revision = "0121"
branch_labels = None
depends_on = None


def upgrade():
    # Fresh installations may already have the current ORM schema.
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("kept_volumes"):
        op.create_table(
            "kept_volumes",
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column("claim", sa.String(63), nullable=False),
            sa.Column("run_id", sa.Uuid(), nullable=False),
            sa.Column("kept_until", sa.DateTime(timezone=True), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint("claim", name="uq_kept_volumes_claim"),
        )
        op.create_index("ix_kept_volumes_run_id", "kept_volumes", ["run_id"])
    columns = {column["name"] for column in inspector.get_columns("projects")}
    if "sandbox_additions" not in columns:
        op.add_column("projects", sa.Column("sandbox_additions", sa.JSON(), nullable=True))


def downgrade():
    inspector = sa.inspect(op.get_bind())
    columns = {column["name"] for column in inspector.get_columns("projects")}
    if "sandbox_additions" in columns:
        with op.batch_alter_table("projects") as batch:
            batch.drop_column("sandbox_additions")
    if inspector.has_table("kept_volumes"):
        op.drop_index("ix_kept_volumes_run_id", table_name="kept_volumes")
        op.drop_table("kept_volumes")
