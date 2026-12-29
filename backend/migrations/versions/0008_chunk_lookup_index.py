"""Speed up ordered document reads and neighboring chunk lookups."""

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade():
    op.create_index(
        "ix_document_chunks_document_chunk_index", "document_chunks", ["document_id", "chunk_index"]
    )


def downgrade():
    op.drop_index("ix_document_chunks_document_chunk_index", table_name="document_chunks")
