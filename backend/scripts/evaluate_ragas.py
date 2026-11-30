"""Score a source-evaluation report with RAGAS and a local Ollama judge.

Requires the optional packages documented in docs/ragas-baseline.md. The report
contains document passages: use synthetic data unless your evaluator is trusted.
"""

import argparse
import importlib.metadata
import json
import math
import os
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path, help="JSON from evaluate_sources.py")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--ollama-url", default="http://127.0.0.1:11434")
    parser.add_argument("--judge-model", default="qwen2.5:3b")
    parser.add_argument("--include-answer-relevancy", action="store_true")
    parser.add_argument("--only-answer-relevancy", action="store_true")
    parser.add_argument("--embedding-model", default="all-minilm")
    args = parser.parse_args()
    os.environ.setdefault("RAGAS_DO_NOT_TRACK", "true")

    from langchain_ollama import ChatOllama, OllamaEmbeddings
    from ragas import EvaluationDataset, evaluate
    from ragas.metrics import (
        AnswerRelevancy,
        Faithfulness,
        LLMContextPrecisionWithReference,
        LLMContextRecall,
    )
    from ragas.run_config import RunConfig

    report = json.loads(args.report.read_text())
    selected = [row for row in report["results"] if row.get("citations")]
    skipped_rows = [row for row in report["results"] if not row.get("citations")]
    skipped = [row["id"] for row in skipped_rows]
    if not selected:
        parser.error("No rows have source passages; review no-context cases separately")
    data = [
        {
            "user_input": row["question"],
            "response": row["answer"],
            "reference": row["reference_answer"],
            "retrieved_contexts": [citation["excerpt"] for citation in row["citations"]],
        }
        for row in selected
    ]
    relevancy = args.include_answer_relevancy or args.only_answer_relevancy
    metrics = (
        []
        if args.only_answer_relevancy
        else [LLMContextPrecisionWithReference(), LLMContextRecall(), Faithfulness()]
    )
    if relevancy:
        metrics.append(AnswerRelevancy())
    result = evaluate(
        dataset=EvaluationDataset.from_list(data),
        metrics=metrics,
        llm=ChatOllama(model=args.judge_model, base_url=args.ollama_url, temperature=0),
        embeddings=(
            OllamaEmbeddings(model=args.embedding_model, base_url=args.ollama_url)
            if relevancy
            else None
        ),
        run_config=RunConfig(timeout=120, max_retries=1, max_workers=1),
        raise_exceptions=False,
    )
    frame = result.to_pandas()
    metric_names = (
        []
        if args.only_answer_relevancy
        else ["llm_context_precision_with_reference", "context_recall", "faithfulness"]
    )
    if relevancy:
        metric_names.append("answer_relevancy")
    scores = []
    for row, (_, result_row) in zip(selected, frame.iterrows(), strict=True):
        metrics = {}
        for name in metric_names:
            value = result_row.get(name)
            metrics[name] = float(value) if value is not None and math.isfinite(value) else None
        scores.append(
            {
                "id": row["id"],
                "answer_origin": row.get("answer_origin", "unknown"),
                "metrics": metrics,
                # High faithfulness does not imply completeness or citation correctness.
                "manual_review_required": True,
                "review_reasons": [
                    reason
                    for condition, reason in (
                        (any(value is None for value in metrics.values()), "missing_metric"),
                        (
                            metrics.get("faithfulness") is not None
                            and metrics["faithfulness"] < 1.0,
                            "faithfulness_below_one",
                        ),
                        (True, "check_completeness_and_citation_support"),
                    )
                    if condition
                ],
            }
        )
    args.output.write_text(
        json.dumps(
            {
                "dataset_sha256": report.get("dataset_sha256"),
                "judge_model": args.judge_model,
                "ragas_version": importlib.metadata.version("ragas"),
                "answer_relevancy_embedding_model": (args.embedding_model if relevancy else None),
                "context_source": "returned citation excerpts, in retrieval order",
                "skipped_no_context_or_error": skipped,
                "skipped_details": [
                    {
                        "id": row["id"],
                        "status": row.get("status"),
                        "answer_origin": row.get("answer_origin"),
                        "response_kind": row.get("response_kind"),
                        "expected_response_kind": row.get("expected_response_kind"),
                        "forbidden_document_ids_returned": row.get(
                            "forbidden_document_ids_returned", []
                        ),
                        "manual_review_required": True,
                    }
                    for row in skipped_rows
                ],
                "scores": scores,
                "caveat": "LLM-judged development metrics; review independently."
                " No-context and account-context cases require separate evaluation.",
            },
            indent=2,
            allow_nan=False,
        )
        + "\n"
    )


if __name__ == "__main__":
    main()
