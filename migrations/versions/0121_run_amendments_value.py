"""Say how an amendment of a run changes the flow the run follows."""

import sqlalchemy as sa
from alembic import op

revision = "0121"
down_revision = "0120"
branch_labels = None
depends_on = None


def upgrade():
    # Fresh installations may already have the current ORM schema.
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("run_amendments")}
    if "value" not in columns:
        op.add_column("run_amendments", sa.Column("value", sa.JSON(), nullable=True))


def downgrade():
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("run_amendments")}
    if "value" in columns:
        with op.batch_alter_table("run_amendments") as batch:
            batch.drop_column("value")
