# Atlas backend

The FastAPI backend manages organisation accounts, document access, ingestion, retrieval and sourced answers. PostgreSQL stores application data, chunks and embeddings; original uploads are stored on disk. The local Docker setup runs ingestion in a separate worker and uses Ollama for embeddings and answer generation.

## Local development

Requires Python 3.12+, `uv`, PostgreSQL and an Ollama instance with the configured models. From the repository root:

```sh
uv sync --directory backend --locked
# Copy backend/.env.example to backend/.env and configure your local services.
uv run --directory backend alembic upgrade head
uv run --directory backend uvicorn main:app --reload
```

For queued ingestion, run the worker separately:

```sh
uv run --directory backend python scripts/ingestion_worker.py --recover-stale-minutes 30
```

See the [root README](../README.md) for the Docker setup, model downloads and frontend. Configuration comes from environment variables or `backend/.env`. Startup requires a database URL and a JWT secret of at least 32 characters. Do not commit credentials.

```sh
uv run --directory backend --locked pytest -q
uv run --directory backend --locked ruff check .
uv run --directory backend --locked ruff format --check .
```

Tests use disposable databases and mocked providers where configured; they do not replace real-model evaluation or production-host testing. Back up existing data and check the migration history before upgrading an existing database.

## Ingestion and retrieval

The upload API accepts text-based PDFs and UTF-8 TXT, Markdown, CSV and TSV files, subject to configured limits. CSV and TSV need a header and consistent column counts; extraction preserves header-to-value associations in each row. Text is extracted, divided into sentence-aware overlapping chunks and embedded by the ingestion worker. Status and source data allow failed processing to be retried. Scanned PDFs need OCR before upload; visual understanding of images, charts and complex tables is future work.

Access is scoped to the current organisation and the user's document permissions before retrieval. The default retrieval strategy is dense similarity; optional lexical and hybrid strategies and a reranker can be configured for evaluation. Answers include citation metadata, including document and page details where available. Citations are source provenance, not proof of factual accuracy.

Default Ollama models are `all-minilm` for embeddings and `qwen2.5:3b` for generation. The optional SentenceTransformers backend requires its extra dependencies and compatible model/dimension settings. Embeddings from different models or revisions should not be mixed; changes may require reprocessing existing documents.

## Password recovery

`LOCAL_DIRECT_PASSWORD_RESET=true` enables a local development shortcut that allows a password to be reset using an email address without mailbox verification. Never expose this mode remotely. Disable it and configure the SMTP-based reset flow for a remote deployment, or leave recovery unavailable until configured and tested. See `backend/.env.example` and the [deployment guide](../deploy/README.md).

`GET /health` reports process liveness and `GET /ready` checks database readiness. Model availability is checked when inference is requested. See [retrieval](../docs/retrieval-optimization.md), [answer evaluation](../docs/answer-evaluation.md) and [verification](../docs/verification.md) for further details.

## Live chat response logs

Each completed chat request writes an INFO-level `rag_response` log containing the full question and answer. When `CHAT_TRACE_LOG_PATH` is set, it also writes a JSONL record with the request ID, retrieval query, ranked excerpts and scores, citations, model/retrieval configuration, initial and final answers, citation-repair status, and stage timings. Logs rotate at 10 MiB with five backups.

```sh
docker compose -p rag-updated logs -f --tail=100 api
docker compose -p rag-updated exec api tail -f /app/.local-logs/chat-traces.jsonl
```

The Compose file stores trace files in the `rag_chat_traces` volume. Copy a snapshot to the workspace with `docker compose -p rag-updated cp api:/app/.local-logs/chat-traces.jsonl backend/.local-logs/chat-traces.jsonl`. Direct local runs can set `CHAT_TRACE_LOG_PATH=.local-logs/chat-traces.jsonl` to write the same file under `backend/`.

These logs include private employee questions, retrieved document excerpts, and answers. Restrict access and retention and redact logs before sharing. They support manual relevance/correctness review; they do not automatically score answer correctness. The HTTP request metrics log still excludes request bodies and credentials.

## Medium performance benchmark

The benchmark creates three clearly named `bench_medium_*` organizations, an administrator and employee per organization, and 300 synthetic text documents (100 per organization). It sends authenticated requests concurrently and writes a JSON report with p50/p95/p99 latency, throughput, errors, answer categories, and labeled Precision@5/Recall@5. The generated content contains no real employee information.

Use a **separate disposable PostgreSQL database** and a separate upload directory. The script refuses to run unless the configured database name contains `benchmark`; it does not delete data. Create a database named `rag_benchmark_medium` with your local PostgreSQL administrator, then in one shell:

```sh
cd backend
export DATABASE_URL='postgresql+psycopg://rag:<local-password>@127.0.0.1:5432/rag_benchmark_medium'
export JWT_SECRET_KEY='benchmark-only-secret-with-at-least-32-characters'
export UPLOAD_DIR='/tmp/atlas-rag-benchmark/uploads'
# Set OLLAMA_BASE_URL to an Ollama endpoint reachable from this shell.
uv run alembic upgrade head
uv run python scripts/benchmark_medium.py seed
uv run python scripts/ingestion_worker.py --once
uv run uvicorn main:app --host 127.0.0.1 --port 8011
```

Wait until all seeded documents are `ready` in the benchmark database. In another shell, use the same benchmark `DATABASE_URL`, `JWT_SECRET_KEY`, and `UPLOAD_DIR`, then run:

```sh
cd backend
uv run python scripts/benchmark_medium.py measure --base-url http://127.0.0.1:8011 --requests 60 --concurrency 3
```

The manifest and report live under `backend/.benchmark/` and are git-ignored. Save the baseline report separately before comparing changes. Retrieval and generation logs include stage durations; ingestion logs include extraction, chunking, embedding, queue wait (for newly queued jobs), and persistence timing. Existing queued documents from before the queue-time migration have unknown queue-wait values. End-to-end timings include HTTP and model work, but exclude browser/network UI overhead. Record host CPU/RAM and the Ollama model digest with each run.

Atlas caches up to 256 recent query embeddings per API process by default. Set `EMBEDDING_QUERY_CACHE_SIZE=0` to disable it or tune the bound for a workload. Compare a change only after running the same request count, concurrency, corpus, models and host configuration; save the two JSON reports separately and compare p50/p95/p99 latency, throughput, errors and retrieval quality.
