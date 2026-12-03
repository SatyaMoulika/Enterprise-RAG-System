"""One ingestion implementation for uploads, reindex workers and source evaluations."""

import re
from dataclasses import asdict, replace

from core.config import settings
from core.errors import InvalidDocument, UploadTooLarge
from services.chunking_service import CHUNKER_VERSION, ChunkingService
from services.embedding_service import EmbeddingService, EmbeddingTextTooLong
from services.loader_service import LoaderService


def embedding_identity():
    base = f"{settings.EMBEDDING_BACKEND}:{settings.EMBEDDING_MODEL}"
    return f"{base}@{settings.EMBEDDING_REVISION}" if settings.EMBEDDING_REVISION else base


def prepare_index(path):
    extracted = LoaderService.extract(path)
    chunks = ChunkingService.chunk_document(extracted)
    indexed = []

    def embed_batch(batch):
        try:
            vectors = EmbeddingService.embed_texts([c.chunk_text for c in batch])
        except EmbeddingTextTooLong:
            if len(batch) > 1:
                middle = len(batch) // 2
                embed_batch(batch[:middle])
                embed_batch(batch[middle:])
                return
            chunk = batch[0]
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
        for chunk, vector in zip(batch, vectors, strict=True):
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
    metadata = {
        "chunker": CHUNKER_VERSION,
        "extractor": "pdf-text-tables-v3",
        "visual_extraction_enabled": settings.VISUAL_EXTRACTION_ENABLED,
        "visual_model": settings.OLLAMA_VISION_MODEL
        if settings.VISUAL_EXTRACTION_ENABLED
        else None,
        "chunk_size": settings.CHUNK_SIZE,
        "chunk_max_characters": settings.CHUNK_MAX_CHARACTERS,
        "overlap": settings.CHUNK_OVERLAP,
        "embedding_model": embedding_identity(),
        "embedding_dimension": settings.EMBEDDING_DIMENSION,
        "embedding_revision_pinned": bool(settings.EMBEDDING_REVISION),
        "page_count": len(extracted.pages),
        "chunk_count": len(indexed),
    }
    return indexed, extracted.warnings, metadata
