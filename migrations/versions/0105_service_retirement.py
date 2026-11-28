"""Keep the search that proves a service is gone, and the places accepted as they are."""

import sqlalchemy as sa
from alembic import op

revision = "0105"
down_revision = "0104"
branch_labels = None
depends_on = None


def upgrade():
    # Fresh installations may already have the current ORM schema.
    have = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("service_replacements")}
    for name in ("retirement_search", "retirement_accepted"):
        if name not in have:
            op.add_column("service_replacements", sa.Column(name, sa.JSON(), nullable=True))


def downgrade():
    with op.batch_alter_table("service_replacements") as batch:
        batch.drop_column("retirement_accepted")
        batch.drop_column("retirement_search")
