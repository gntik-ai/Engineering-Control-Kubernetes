"""Keep how a closed bug was fixed: what closed its issue and the files that changed. And
how well the ranking of likely files does on those bugs."""

import sqlalchemy as sa
from alembic import op

revision = "0116"
down_revision = "0115"
branch_labels = None
depends_on = None


def upgrade():
    # Fresh installations may already have the current ORM schema.
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("suspect_measurements"):
        op.create_table(
            "suspect_measurements",
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column(
                "project_id",
                sa.Uuid(),
                sa.ForeignKey("projects.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("run_id", sa.Uuid(), nullable=False, unique=True),
            sa.Column("state", sa.String(8), nullable=False),
            sa.Column("detail", sa.String(300), nullable=True),
            sa.Column("summary", sa.JSON(), nullable=True),
            sa.Column("cases", sa.JSON(), nullable=True),
            sa.Column("measured_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index(
            "ix_suspect_measurements_project_id", "suspect_measurements", ["project_id"]
        )
    if inspector.has_table("bug_fixes"):
        return
    op.create_table(
        "bug_fixes",
        sa.Column("item_id", sa.Uuid(), primary_key=True),
        sa.Column(
            "project_id",
            sa.Uuid(),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("state", sa.String(8), nullable=False),
        sa.Column("source", sa.String(8), nullable=True),
        sa.Column("pull", sa.Integer(), nullable=True),
        sa.Column("sha", sa.String(40), nullable=True),
        sa.Column("title", sa.String(300), nullable=True),
        sa.Column("fixed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("files", sa.JSON(), nullable=True),
        sa.Column("detail", sa.String(300), nullable=True),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_bug_fixes_project_id", "bug_fixes", ["project_id"])
    op.create_index("ix_bug_fixes_state", "bug_fixes", ["state"])


def downgrade():
    op.drop_index("ix_suspect_measurements_project_id", table_name="suspect_measurements")
    op.drop_table("suspect_measurements")
    op.drop_index("ix_bug_fixes_state", table_name="bug_fixes")
    op.drop_index("ix_bug_fixes_project_id", table_name="bug_fixes")
    op.drop_table("bug_fixes")
