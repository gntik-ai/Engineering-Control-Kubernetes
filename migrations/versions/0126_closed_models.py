"""Keep the models of an account that its provider refuses for now, each until when: a
limit on one model closes that model, not the account."""

import sqlalchemy as sa
from alembic import op

revision = "0126"
down_revision = "0125"
branch_labels = None
depends_on = None


def upgrade():
    # Fresh installations may already have the current ORM schema.
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("provider_accounts")}
    if "closed_models" not in columns:
        op.add_column("provider_accounts", sa.Column("closed_models", sa.JSON(), nullable=True))


def downgrade():
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("provider_accounts")}
    if "closed_models" in columns:
        with op.batch_alter_table("provider_accounts") as batch:
            batch.drop_column("closed_models")
