"""Track when a document enters the ingestion queue.

Revision ID: 0009_document_index_queue_time
Revises: 0008_chunk_lookup_index
"""

import sqlalchemy as sa
from alembic import op

revision = "0009_document_index_queue_time"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "documents",
        sa.Column("index_queued_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade():
    op.drop_column("documents", "index_queued_at")
