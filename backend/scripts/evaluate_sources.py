"""Run the real pipeline against source files in a new disposable SQLite database."""

import argparse
import json
import os
import secrets
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dataset",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "evaluation/sources/cases.json",
    )
    parser.add_argument("--allow-inference", action="store_true")
    parser.add_argument("--case-ids", help="Comma-separated source case IDs")
    parser.add_argument(
        "--prompt-version", help="Evaluation-only prompt variant; live settings are unchanged"
    )
    args = parser.parse_args()
    if not args.allow_inference:
        parser.error("This runs your configured models. Select --allow-inference to continue")
    # Set before any application imports. A real development DB is never touched.
    with TemporaryDirectory(prefix="rag-source-review-") as directory:
        os.environ["DATABASE_URL"] = "sqlite:///" + str(Path(directory) / "review.db")
        os.environ["UPLOAD_DIR"] = str(Path(directory) / "uploads")
        os.environ["JWT_SECRET_KEY"] = secrets.token_hex(32)
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from core.config import settings
        from database.base import Base
        from database.session import SessionLocal, engine
        from evaluation.sources import evaluate_sources
        from models.document_chunk import DocumentChunk  # noqa: F401
        from services.generation_protocol import PROMPTS, chat_payload
        from services.llm_service import LLMService

        if args.prompt_version:
            if args.prompt_version not in PROMPTS:
                parser.error("Unknown evaluation prompt version")

            def generate_with_variant(cls, question, context):
                payload = chat_payload(
                    question,
                    context,
                    settings.OLLAMA_CHAT_MODEL,
                    temperature=settings.GENERATION_TEMPERATURE,
                    context_tokens=settings.GENERATION_CONTEXT_TOKENS,
                    answer_tokens=settings.GENERATION_MAX_TOKENS,
                    prompt_version=args.prompt_version,
                    structured=True,
                )
                return cls._request(payload)

            LLMService.generate = classmethod(generate_with_variant)

        Base.metadata.create_all(engine)
        data = json.loads(args.dataset.read_text())
        if args.case_ids:
            selected = set(args.case_ids.split(","))
            if not selected <= {row["id"] for row in data["queries"]}:
                parser.error("Unknown source case ID")
            data["queries"] = [row for row in data["queries"] if row["id"] in selected]
        with SessionLocal() as db:
            report = evaluate_sources(data, args.dataset.parent, db)
        if args.prompt_version:
            report["prompt_version"] = args.prompt_version
            report["evaluation_prompt_note"] = (
                "First generation uses the selected evaluation-only prompt; citation repair uses the live prompt."
            )
        report["runtime"] = {
            name: getattr(settings, name)
            for name in (
                "RETRIEVAL_STRATEGY",
                "RETRIEVAL_TOP_K",
                "RETRIEVAL_CANDIDATES",
                "RETRIEVAL_MIN_SIMILARITY",
                "RETRIEVAL_NEIGHBORS",
                "RETRIEVAL_CONTEXT_CHARACTERS",
                "RERANKER_MODE",
                "RERANKER_MODEL",
                "EMBEDDING_BACKEND",
                "EMBEDDING_MODEL",
                "EMBEDDING_REVISION",
                "OLLAMA_CHAT_MODEL",
                "FINANCIAL_CALCULATIONS_ENABLED",
                "GENERATION_CONTEXT_TOKENS",
                "GENERATION_MAX_TOKENS",
                "GENERATION_TEMPERATURE",
            )
        }
        engine.dispose()
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
