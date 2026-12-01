"""Let a project name the decision model that weighs a fix and the third model that
reads one in doubt. And keep, with how a closed bug was fixed, the pull requests that
name its issue and were not what fixed it."""

import sqlalchemy as sa
from alembic import op

revision = "0117"
down_revision = "0116"
branch_labels = None
depends_on = None

_SETTINGS = (
    ("fix_provider", 32),
    ("fix_model", 200),
    ("fix_third_provider", 32),
    ("fix_third_model", 200),
)


def upgrade():
    # Fresh installations may already have the current ORM schema.
    inspector = sa.inspect(op.get_bind())
    have = {c["name"] for c in inspector.get_columns("review_settings")}
    for name, length in _SETTINGS:
        if name not in have:
            op.add_column("review_settings", sa.Column(name, sa.String(length), nullable=True))
    if "more" not in {c["name"] for c in inspector.get_columns("bug_fixes")}:
        op.add_column("bug_fixes", sa.Column("more", sa.JSON(), nullable=True))


def downgrade():
    with op.batch_alter_table("bug_fixes") as batch:
        batch.drop_column("more")
    with op.batch_alter_table("review_settings") as batch:
        for name, _length in reversed(_SETTINGS):
            batch.drop_column(name)
