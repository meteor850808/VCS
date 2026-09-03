"""Migration: add updated_at column to spatial feature tables."""
from alembic import op
import sqlalchemy as sa

revision = "0003f_add_spatial_updated_at"
down_revision = "0003e_add_stored_file_id"
branch_labels = None
depends_on = None


def upgrade():
    for table in ["point_features", "line_features", "polygon_features"]:
        op.add_column(
            table,
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        )


def downgrade():
    for table in ["point_features", "line_features", "polygon_features"]:
        op.drop_column(table, "updated_at")
