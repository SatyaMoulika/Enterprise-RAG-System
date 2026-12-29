from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Table
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from core.config import settings
from database.base import Base
from models.document import Document
from models.document_chunk import DocumentChunk
from models.enterprise import Enterprise
from models.user import User  # noqa: F401  (registers the users table)
from services.chunking_service import TABLE_KEY, ChunkingService
from services.embedding_service import EmbeddingService
from services.indexing_service import embedding_identity
from services.loader_service import LoaderService
from services.retrieval_service import RetrievalService


def make_pdf(path, rows=30):
    data = [["Name", "Title"]] + [[f"Person{i}", f"Role number {i}"] for i in range(rows)]
    SimpleDocTemplate(str(path)).build(
        [
            Paragraph("Leadership overview for the company.", getSampleStyleSheet()["Normal"]),
            Table(data, style=[("GRID", (0, 0), (-1, -1), 0.5, "black")]),
        ]
    )


def chunks_for(tmp_path):
    make_pdf(tmp_path / "t.pdf")
    return ChunkingService.chunk_document(LoaderService.extract(tmp_path / "t.pdf"))


def test_table_appears_once_and_splits_between_rows(tmp_path):
    chunks = chunks_for(tmp_path)
    tables = [c for c in chunks if c.section_key.startswith(TABLE_KEY)]
    assert len(tables) > 1
    assert all(c.chunk_text.startswith("| Name | Title |\n| --- |") for c in tables)
    assert all(line.endswith("|") for c in tables for line in c.chunk_text.splitlines())
    assert sum(c.chunk_text.count("Person7 ") for c in chunks) == 1
    assert any("Leadership overview" in c.chunk_text for c in chunks)


def test_one_matching_piece_returns_the_whole_table(tmp_path, monkeypatch):
    chunks = chunks_for(tmp_path)
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    monkeypatch.setattr(settings, "RETRIEVAL_STRATEGY", "bm25")
    with Session(engine) as db:
        db.add(Enterprise(id=1, name="x"))
        db.add(Document(id=1, enterprise_id=1, title="t.pdf", file_path="t", visibility="company"))
        for index, c in enumerate(chunks):
            db.add(
                DocumentChunk(
                    document_id=1,
                    enterprise_id=1,
                    chunk_index=index,
                    embedding_model=embedding_identity(),
                    **vars(c),
                )
            )
        db.commit()
        result = RetrievalService.retrieve("Person29", 1, db)
    table = result[0]["chunk_text"]
    assert all(f"| Person{i} |" in table for i in range(30))
    assert table.count("| Name | Title |") == 1


def test_semantic_chunking_breaks_at_topic_change(monkeypatch):
    monkeypatch.setattr(settings, "SEMANTIC_CHUNKING", True)
    monkeypatch.setattr(
        EmbeddingService,
        "embed_texts",
        classmethod(lambda cls, texts: [[1, 0] if "leave" in t else [0, 1] for t in texts]),
    )
    text = "Annual leave is paid to staff. " * 8 + "Laptops are replaced every cycle. " * 8
    chunks = ChunkingService.chunk_text(text)
    assert not any("leave" in c and "Laptops" in c for c in chunks)