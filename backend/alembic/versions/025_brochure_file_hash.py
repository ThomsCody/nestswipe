"""Index brochure file hashes independently of web listing IDs.

Revision ID: 025
Revises: 024
"""

import sqlalchemy as sa
from alembic import op

revision = "025"
down_revision = "024"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("listing_brochures", sa.Column("file_sha256", sa.String(64)))
    op.create_index(
        "ix_listing_brochures_file_sha256", "listing_brochures", ["file_sha256"]
    )


def downgrade():
    op.drop_index("ix_listing_brochures_file_sha256", table_name="listing_brochures")
    op.drop_column("listing_brochures", "file_sha256")
