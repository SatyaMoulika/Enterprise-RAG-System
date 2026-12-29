"""One ingestion implementation for uploads, reindex workers and source evaluations."""

import logging
import re
from dataclasses import asdict, replace
from time import perf_counter

from core.config import settings
from core.errors import InvalidDocument, UploadTooLarge
from services.chunking_service import CHUNKER_VERSION, TABLE_KEY, ChunkingService
from services.embedding_service import EmbeddingService, EmbeddingTextTooLong
from services.loader_service import LoaderService

logger = logging.getLogger("uvicorn.error")


def embedding_identity():
    base = f"{settings.EMBEDDING_BACKEND}:{settings.EMBEDDING_MODEL}"
    return f"{base}@{settings.EMBEDDING_REVISION}" if settings.EMBEDDING_REVISION else base


def prepare_index(path):
    total_started = perf_counter()
    stage_started = perf_counter()
    extracted = LoaderService.extract(path)
    extraction_ms = (perf_counter() - stage_started) * 1000
    stage_started = perf_counter()
    chunks = ChunkingService.chunk_document(extracted)
    chunking_ms = (perf_counter() - stage_started) * 1000
    indexed = []
    stage_started = perf_counter()

    def embed_batch(batch):
        try:
            embedding_texts = []
            stored_chunks = []
            for chunk in batch:
                if (chunk.section_key or "").startswith(TABLE_KEY):
                    lines = chunk.chunk_text.splitlines()
                    if len(lines) >= 3 and lines[1].strip().startswith("|"):
                        headers = [cell.strip() for cell in lines[0].strip("|").split("|")]
                        rows = []
                        for line in lines[2:]:
                            values = [cell.strip() for cell in line.strip("|").split("|")]
                            rows.append(
                                "; ".join(
                                    f"{header}: {value}"
                                    for header, value in zip(headers, values, strict=False)
                                    if value
                                )
                            )
                        table_text = "\n".join(f"Table 1 row: {row}." for row in rows)
                        embedding_texts.append(table_text)
                        stored_chunks.append(replace(chunk, chunk_text=table_text))
                        continue
                embedding_texts.append(chunk.chunk_text)
                stored_chunks.append(chunk)
            vectors = EmbeddingService.embed_texts(embedding_texts)
        except EmbeddingTextTooLong:
            if len(batch) > 1:
                middle = len(batch) // 2
                embed_batch(batch[:middle])
                embed_batch(batch[middle:])
                return
            chunk = batch[0]
            if (chunk.section_key or "").startswith(TABLE_KEY):
                lines = chunk.chunk_text.splitlines()
                header, rows = lines[:2], lines[2:]
                if len(rows) < 2:
                    raise InvalidDocument("A table row is too long for the embedding model")
                middle = len(rows) // 2
                for half in (rows[:middle], rows[middle:]):
                    embed_batch([replace(chunk, chunk_text="\n".join([*header, *half]))])
                return
            boundaries = list(re.finditer(r"\s+", chunk.chunk_text))
            if not boundaries:
                raise InvalidDocument(
                    "A document passage cannot be split to fit the embedding model"
                ) from None
            split = min(boundaries, key=lambda m: abs(m.start() - len(chunk.chunk_text) / 2))
            left = replace(
                chunk,
                chunk_text=chunk.chunk_text[: split.start()],
                end_offset=chunk.start_offset + split.start(),
            )
            right = replace(
                chunk,
                chunk_text=chunk.chunk_text[split.end() :],
                start_offset=chunk.start_offset + split.end(),
            )
            embed_batch([left, right])
            return
        for chunk, vector in zip(stored_chunks, vectors, strict=True):
            if len(indexed) >= settings.MAX_DOCUMENT_CHUNKS:
                raise UploadTooLarge("Document has too many chunks")
            indexed.append(
                {
                    **asdict(chunk),
                    "embedding": vector,
                    "embedding_model": embedding_identity(),
                    "chunk_index": len(indexed),
                }
            )

    for start in range(0, len(chunks), settings.EMBEDDING_BATCH_SIZE):
        embed_batch(chunks[start : start + settings.EMBEDDING_BATCH_SIZE])
    logger.info(
        "rag_stage stage=ingestion_index extraction_ms=%.1f chunking_ms=%.1f "
        "embedding_ms=%.1f chunks=%d total_ms=%.1f",
        extraction_ms,
        chunking_ms,
        (perf_counter() - stage_started) * 1000,
        len(indexed),
        (perf_counter() - total_started) * 1000,
    )
    metadata = {
        "chunker": CHUNKER_VERSION,
        "extractor": "pdf-text-tables-v4",
        "visual_extraction_enabled": settings.VISUAL_EXTRACTION_ENABLED,
        "visual_model": settings.OLLAMA_VISION_MODEL
        if settings.VISUAL_EXTRACTION_ENABLED
        else None,
        "chunk_size": settings.CHUNK_SIZE,
        "chunk_max_characters": settings.CHUNK_MAX_CHARACTERS,
        "overlap": settings.CHUNK_OVERLAP,
        "semantic_chunking": settings.SEMANTIC_CHUNKING,
        "embedding_model": embedding_identity(),
        "embedding_dimension": settings.EMBEDDING_DIMENSION,
        "embedding_revision_pinned": bool(settings.EMBEDDING_REVISION),
        "page_count": len(extracted.pages),
        "chunk_count": len(indexed),
    }
    return indexed, extracted.warnings, metadata
