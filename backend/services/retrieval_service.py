import logging
import re
from collections import defaultdict
from dataclasses import replace
from time import perf_counter

from fastapi import HTTPException
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import defer

from core.config import settings
from core.errors import ProviderUnavailable
from models.document import Document
from models.document_chunk import DocumentChunk
from services.chunking_service import TABLE_KEY
from services.document_access import accessible_documents, require_document_read_access
from services.embedding_service import EmbeddingService
from services.generation_protocol import chat_payload, prompt_size
from services.indexing_service import embedding_identity
from services.prompt_service import PromptService
from services.reranking_service import rerank_chunks
from services.search import SearchChunk, select_context, stream_candidates

logger = logging.getLogger("uvicorn.error")


def context_budget(question):
    try:
        payload = chat_payload(
            question,
            "",
            settings.OLLAMA_CHAT_MODEL,
            structured=True,
            context_tokens=settings.GENERATION_CONTEXT_TOKENS,
            answer_tokens=settings.GENERATION_MAX_TOKENS,
        )
    except ValueError as exc:
        raise ProviderUnavailable("The question exceeds the configured generation budget") from exc
    return (
        settings.GENERATION_CONTEXT_TOKENS
        - settings.GENERATION_MAX_TOKENS
        - prompt_size(payload)
        - 256
    )


def selected_document_context(db, base, available_bytes):
    """Read a short selected file completely, without requiring query similarity.

    None means the file is too large for a full read and must use ranked search.
    The caller's query already enforces workspace and document permissions.
    """
    result = db.execute(
        base.options(defer(DocumentChunk.embedding))
        .order_by(None)
        .order_by(DocumentChunk.chunk_index, DocumentChunk.id)
        .execution_options(yield_per=64)
    )
    passages = []
    characters = byte_count = 0
    try:
        for chunk, title in result:
            passages.append(source_chunk(chunk, title, False))
            text = PromptService.format_excerpt(passages[-1].context(), len(passages))
            separator = 2 if len(passages) > 1 else 0
            characters += len(text) + separator
            byte_count += len(text.encode("utf-8")) + separator
            if characters > settings.RETRIEVAL_CONTEXT_CHARACTERS or byte_count > available_bytes:
                return None
    finally:
        result.close()
    groups = []
    for passage in passages:
        if (
            groups
            and passage.section_key
            and passage.section_key == groups[-1][-1].section_key
            and passage.document_id == groups[-1][-1].document_id
            and passage.chunk_index == groups[-1][-1].chunk_index + 1
        ):
            groups[-1].append(passage)
        else:
            groups.append([passage])
    return [
        expand_evidence(group[0], group) if group[0].section_key else group[0] for group in groups
    ]


def source_chunk(c, title, include_embedding=True):
    return SearchChunk(
        id=c.id,
        document_id=c.document_id,
        title=title,
        chunk_index=c.chunk_index,
        chunk_text=c.chunk_text,
        embedding=c.embedding if include_embedding else None,
        **{
            name: getattr(c, name)
            for name in (
                "page_start",
                "page_end",
                "section",
                "section_key",
                "start_offset",
                "end_offset",
            )
        },
    )


def expand_evidence(anchor, neighbors):
    """Merge only contiguous chunks in a known source section; never infer ownership."""
    if not anchor.section_key or not neighbors:
        return anchor
    rows = sorted(
        [
            c
            for c in neighbors
            if c.document_id == anchor.document_id and c.section_key == anchor.section_key
        ],
        key=lambda c: c.chunk_index,
    )
    if not rows or anchor.chunk_index not in {c.chunk_index for c in rows}:
        return anchor
    if any(b.chunk_index != a.chunk_index + 1 for a, b in zip(rows, rows[1:])):
        return anchor
    is_table = anchor.section_key.startswith(TABLE_KEY)
    text = rows[0].chunk_text
    for previous, current in zip(rows, rows[1:]):
        if is_table:
            # Drop the repeated header and separator lines.
            text += "\n" + "\n".join(current.chunk_text.splitlines()[2:])
            continue
        overlap = 0
        if (
            current.page_start == previous.page_end
            and previous.end_offset is not None
            and current.start_offset is not None
        ):
            overlap = max(0, previous.end_offset - current.start_offset)
        text += ("" if overlap else "\n\n") + current.chunk_text[overlap:]
    same_page = rows[0].page_start == rows[-1].page_end
    return replace(
        anchor,
        chunk_index=rows[0].chunk_index,
        chunk_end_index=rows[-1].chunk_index,
        chunk_text=text,
        page_start=rows[0].page_start,
        page_end=rows[-1].page_end,
        start_offset=rows[0].start_offset if same_page else None,
        end_offset=rows[-1].end_offset if same_page else None,
    )


class RetrievalService:
    @classmethod
    def retrieve(
        cls,
        question,
        enterprise_id,
        db,
        top_k=None,
        user=None,
        document_id=None,
        context_question=None,
    ):
        retrieval_started = perf_counter()
        document = (
            require_document_read_access(db, document_id, enterprise_id, user)
            if document_id is not None
            else None
        )
        # Scope before either ranker and again before adjacent source expansion.
        conditions = [
            DocumentChunk.enterprise_id == enterprise_id,
            Document.enterprise_id == enterprise_id,
            accessible_documents(user),
        ]
        if document_id is not None:
            conditions.append(Document.id == document_id)
        if settings.RETRIEVAL_STRATEGY == "dense" and document_id is None:
            conditions.extend(
                [
                    DocumentChunk.embedding.is_not(None),
                    DocumentChunk.embedding_model == embedding_identity(),
                ]
            )
        base = (
            select(DocumentChunk, Document.title)
            .join(Document, Document.id == DocumentChunk.document_id)
            .where(*conditions)
            .order_by(DocumentChunk.id)
        )
        if db.execute(base.with_only_columns(DocumentChunk.id).limit(1)).first() is None:
            if document is not None:
                if document.index_status in {"queued", "indexing"}:
                    detail = "This document is still being prepared. Wait for the upload to finish and try again."
                elif document.index_status == "failed":
                    detail = "Upload failed for this document. Ask your administrator to try again."
                else:
                    detail = "This document is not ready for questions. Ask your administrator to upload it again."
                raise HTTPException(409, detail)
            return []
        available_bytes = context_budget(
            context_question if context_question is not None else question
        )
        if document_id is not None:
            complete = selected_document_context(db, base, available_bytes)
            if complete is not None:
                return [chunk.context() for chunk in complete]
        leave_query = re.search(r"\b(?:pto|leaves)\b", question, re.IGNORECASE)
        strategy = (
            "hybrid"
            if (document_id is not None or leave_query) and settings.RETRIEVAL_STRATEGY == "dense"
            else settings.RETRIEVAL_STRATEGY
        )
        try:
            embedding_started = perf_counter()
            query = None if strategy == "bm25" else EmbeddingService.embed_query(question)
            embedding_ms = (perf_counter() - embedding_started) * 1000
        except ProviderUnavailable:
            if document_id is None:
                raise
            strategy, query = "bm25", None
            embedding_ms = None

        def stream(include_embeddings=True):
            statement = base if include_embeddings else base.options(defer(DocumentChunk.embedding))
            result = db.execute(statement.execution_options(yield_per=128))
            try:
                for c, title in result:
                    valid_model = c.embedding_model == embedding_identity()
                    yield source_chunk(
                        c,
                        title,
                        include_embedding=valid_model and include_embeddings,
                    )
            finally:
                result.close()

        limit = settings.RETRIEVAL_TOP_K if top_k is None else top_k
        candidates = stream_candidates(
            lambda: stream(strategy != "bm25"),
            question,
            query,
            strategy=strategy,
            candidate_k=max(settings.RETRIEVAL_CANDIDATES, limit),
            min_similarity=settings.RETRIEVAL_MIN_SIMILARITY if document_id is None else 0.0,
            lexical_factory=lambda: stream(False),
        )
        # Fetch all candidate windows in one scoped query rather than once per anchor.
        radius = settings.RETRIEVAL_NEIGHBORS
        windows = defaultdict(set)
        table_keys = {
            (c.document_id, c.section_key)
            for c in candidates
            if (c.section_key or "").startswith(TABLE_KEY)
        }
        if radius:
            for anchor in candidates:
                if anchor.section_key and (anchor.document_id, anchor.section_key) not in table_keys:
                    windows[anchor.document_id].update(
                        range(anchor.chunk_index - radius, anchor.chunk_index + radius + 1)
                    )
        adjacent_by_document = defaultdict(list)
        if windows or table_keys:
            predicates = [
                and_(
                    DocumentChunk.document_id == document_id, DocumentChunk.chunk_index.in_(indices)
                )
                for document_id, indices in windows.items()
            ] + [
                and_(DocumentChunk.document_id == doc, DocumentChunk.section_key == key)
                for doc, key in table_keys
            ]
            for chunk, title in db.execute(
                base.options(defer(DocumentChunk.embedding)).where(or_(*predicates))
            ):
                adjacent_by_document[chunk.document_id].append(source_chunk(chunk, title, False))
        expanded = []
        for anchor in candidates:
            is_table = (anchor.document_id, anchor.section_key) in table_keys
            if anchor.section_key and (radius or is_table):
                adjacent = [
                    chunk
                    for chunk in adjacent_by_document[anchor.document_id]
                    if is_table or abs(chunk.chunk_index - anchor.chunk_index) <= radius
                ]
                anchor = expand_evidence(anchor, adjacent)
            expanded.append(anchor)
        if leave_query and strategy == "hybrid":
            # Exact leave terminology is especially useful for policy tables;
            # retain dense candidates as fallback when they have no lexical match.
            expanded.sort(key=lambda chunk: -(chunk.lexical_score or 0.0))
        if settings.RERANKER_MODE == "cross_encoder":
            expanded = rerank_chunks(question, expanded, settings.RERANKER_MODEL)
        result = select_context(
            expanded,
            top_k=limit,
            context_characters=settings.RETRIEVAL_CONTEXT_CHARACTERS,
            max_per_document=settings.RETRIEVAL_MAX_DOCUMENT_CHUNKS,
            context_bytes=max(0, available_bytes),
        )
        logger.info(
            "rag_stage stage=retrieval strategy=%s query_embedding_ms=%s elapsed_ms=%.1f "
            "candidate_count=%d selected_count=%d",
            strategy,
            "skipped" if embedding_ms is None else f"{embedding_ms:.1f}",
            (perf_counter() - retrieval_started) * 1000,
            len(candidates),
            len(result),
        )
        return [chunk.context() for chunk in result]