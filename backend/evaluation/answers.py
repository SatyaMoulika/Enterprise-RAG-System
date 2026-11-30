"""Answer review packs. Format checks are automatic; correctness/support need reviewed claims."""

import copy
import random
import re
import time
from collections.abc import Callable
from dataclasses import dataclass

from evaluation.metrics import retrieval_metrics
from services.generation_protocol import NO_CONTEXT_ANSWER, PROMPT_VERSION
from services.prompt_service import PromptService
from services.search import SearchChunk, rank_candidates, select_context


@dataclass(frozen=True)
class GeneratedAnswer:
    text: str
    prompt_tokens: int | None = None
    answer_tokens: int | None = None


def citation_references(answer: str, excerpt_count: int) -> dict:
    # This checks marker syntax/range only. It does not assess support for a claim.
    markers = [int(m) for m in re.findall(r"(?<!!)\[(\d+)\](?!\()", answer)]
    invalid = [marker for marker in markers if marker < 1 or marker > excerpt_count]
    return {
        "markers": markers,
        "invalid_markers": invalid,
        "valid_marker_fraction": (len(markers) - len(invalid)) / len(markers) if markers else None,
    }


def evaluate_answers(
    data: dict,
    embed: Callable,
    generate: Callable,
    *,
    strategy="dense",
    profiles=("baseline", "compact"),
    candidate_k=20,
    context_characters=24000,
    rerank: Callable | None = None,
    prompt_generators: dict[str, Callable] | None = None,
    excerpt_order: str = "ranked",
    order_seed: int = 0,
    answer_check: Callable | None = None,
    answer_override: Callable | None = None,
) -> dict:
    if (
        not profiles
        or len(set(profiles)) != len(profiles)
        or not set(profiles) <= {"baseline", "compact", "reranked"}
        or ("reranked" in profiles and rerank is None)
    ):
        raise ValueError("Invalid answer evaluation profiles")
    if excerpt_order not in {"ranked", "reversed", "shuffled"}:
        raise ValueError("Invalid excerpt order")
    if candidate_k < 5 or context_characters < 1:
        raise ValueError("Invalid evaluation limits")
    texts = [c["chunk_text"] for c in data["chunks"]] + [q["question"] for q in data["queries"]]
    start = time.perf_counter()
    vectors = embed(texts) if strategy != "bm25" else [None] * len(texts)
    embedding_seconds = time.perf_counter() - start if strategy != "bm25" else None
    if len(vectors) != len(texts):
        raise ValueError("Embedding result length mismatch")
    chunks = [
        SearchChunk(**{**c, "embedding": v})
        for c, v in zip(data["chunks"], vectors[: len(data["chunks"])], strict=True)
    ]
    results = []
    for query, vector in zip(data["queries"], vectors[len(chunks) :], strict=True):
        start = time.perf_counter()
        candidates = rank_candidates(
            chunks, query["question"], vector, strategy=strategy, candidate_k=candidate_k
        )
        ranking_seconds = time.perf_counter() - start
        reranked = None
        rerank_error = False
        rerank_seconds = None
        if "reranked" in profiles:
            start = time.perf_counter()
            try:
                reranked = rerank(query["question"], candidates)
            except Exception:
                rerank_error = True
            rerank_seconds = time.perf_counter() - start
        for profile in profiles:
            k = 5 if profile == "baseline" else 2
            result = {
                "id": query["id"],
                "profile": profile,
                "question": query["question"],
                "reference_answer": query["reference_answer"],
                "relevant_ids": query["relevant_ids"],
                "top_k": k,
                "ranking_seconds": ranking_seconds,
                "reranking_seconds": rerank_seconds if profile == "reranked" else None,
                "review": {"correct": None, "refused": None, "claims": []},
            }
            if profile == "reranked" and rerank_error:
                results.append(
                    {**result, "status": "reranker_error", "answer": None, "excerpts": []}
                )
                continue
            selected = select_context(
                reranked if profile == "reranked" else candidates,
                top_k=k,
                context_characters=context_characters,
            )
            ranked_ids = [c.id for c in selected]
            if excerpt_order == "reversed":
                selected = list(reversed(selected))
            elif excerpt_order == "shuffled":
                selected = selected.copy()
                random.Random(f"{order_seed}:{query['id']}").shuffle(selected)
            context = PromptService.build_context([c.context() for c in selected])
            result.update(
                {
                    "retrieved_ids": [c.id for c in selected],
                    "ranked_ids": ranked_ids,
                    "excerpt_order": excerpt_order,
                    "retrieval_metrics": retrieval_metrics(
                        ranked_ids, set(query["relevant_ids"]), k
                    ),
                    "context_characters": len(context),
                    "excerpts": [
                        {"marker": i, "chunk_id": c.id, **c.context()}
                        for i, c in enumerate(selected, 1)
                    ],
                }
            )
            base_result = result
            for version, generator in (prompt_generators or {PROMPT_VERSION: generate}).items():
                result = copy.deepcopy(base_result)
                if prompt_generators:
                    result["profile"] = f"{profile}/{version}"
                result["prompt_version"] = version
                start = time.perf_counter()
                try:
                    calculation = (
                        answer_override(query["question"], [c.context() for c in selected])
                        if selected and answer_override
                        else None
                    )
                    if calculation is not None:
                        output = GeneratedAnswer(calculation["answer"])
                        result["financial_calculation"] = calculation
                        result["answer_origin"] = "deterministic_salary"
                    else:
                        output = (
                            generator(query["question"], context)
                            if selected
                            else GeneratedAnswer(NO_CONTEXT_ANSWER)
                        )
                        result["answer_origin"] = "model" if selected else "no_context"
                    if not isinstance(output, GeneratedAnswer) or not output.text.strip():
                        raise ValueError("Invalid generated answer")
                    result.update(
                        {
                            "status": "ok" if selected else "no_context",
                            "answer": output.text,
                            "generation_seconds": time.perf_counter() - start if selected else None,
                            "prompt_tokens": output.prompt_tokens,
                            "answer_tokens": output.answer_tokens,
                            "citation_reference_check": citation_references(
                                output.text, len(selected)
                            ),
                        }
                    )
                except Exception:
                    result.update(
                        {
                            "status": "provider_error",
                            "answer": None,
                            "generation_seconds": time.perf_counter() - start,
                            "error": "Generation failed. Check the model/provider; no answer was fabricated.",
                        }
                    )
                if answer_check is not None and result["status"] == "ok":
                    try:
                        result["salary_support_review"] = answer_check(
                            query["question"], result["answer"], result["excerpts"]
                        )
                    except Exception:
                        result["salary_support_review"] = {
                            "status": "check_error",
                            "verdict": None,
                            "human_review_required": True,
                        }
                results.append(result)
    return {
        "dataset_description": data.get("description"),
        "prompt_version": None if prompt_generators else PROMPT_VERSION,
        "prompt_versions": list(prompt_generators or {PROMPT_VERSION: generate}),
        "strategy": strategy,
        "excerpt_order": excerpt_order,
        "order_seed": order_seed if excerpt_order == "shuffled" else None,
        "embedding_batch_seconds": embedding_seconds,
        "results": results,
        "review_instructions": "Fill correct/refused with booleans after inspecting the reference and excerpts. Add claims with text, supported, cited and citation_supported booleans (or null when unreviewed). Citation markers alone do not establish support. Do not include irrelevant/private document content in shared reports.",
        "caveat": "No automated faithfulness/correctness claim. Review fields are intentionally unscored until reviewed. The compact profile changes context size, not calibrated evidence rejection.",
    }


def summarize_reviews(report: dict, *, require_complete=False) -> dict:
    missing = []
    for row in report["results"]:
        review = row.get("review", {})
        identity = (row["profile"], row["id"])
        if row.get("forbidden_document_ids_returned"):
            missing.append((identity, "forbidden source returned"))
        if row["status"] not in {"ok", "no_context"}:
            missing.append((identity, "pipeline error"))
        elif type(review.get("correct")) is not bool or type(review.get("refused")) is not bool:
            missing.append((identity, "answer not reviewed"))
        elif not review["refused"] and (
            not review.get("claims")
            or any(
                type(claim.get("supported")) is not bool
                or type(claim.get("cited")) is not bool
                or (claim.get("cited") and type(claim.get("citation_supported")) is not bool)
                for claim in review.get("claims", [])
            )
        ):
            missing.append((identity, "claims not fully reviewed"))
        if any(type(fact.get("present")) is not bool for fact in review.get("required_facts", [])):
            missing.append((identity, "required facts not fully reviewed"))
    if require_complete and (missing or not report["results"]):
        raise ValueError(
            "Quality gate requires completed answer/claim reviews and no pipeline errors"
        )
    groups = {}
    seen = set()
    for row in report["results"]:
        identity = (row["profile"], row["id"])
        if identity in seen:
            raise ValueError("Duplicate review entry")
        seen.add(identity)
        group = groups.setdefault(
            row["profile"],
            {
                "completed": 0,
                "errors": 0,
                "correct": [],
                "answerable_refusals": [],
                "unanswerable_refusals": [],
                "support": [],
                "coverage": [],
                "citation_support": [],
                "required_facts": [],
                "forbidden_source_cases": 0,
            },
        )
        if row["status"] not in {"ok", "no_context"}:
            group["errors"] += 1
            continue
        group["completed"] += 1
        if row.get("forbidden_document_ids_returned"):
            group["forbidden_source_cases"] += 1
        review = row.get("review", {})
        for key in ["correct", "refused"]:
            if review.get(key) is not None and type(review[key]) is not bool:
                raise ValueError("Review values must be boolean or null")
        answerable = (
            bool(row["relevant_ids"]) or row.get("expected_response_kind") == "account_context"
        )
        if answerable and review.get("correct") is not None:
            group["correct"].append(review["correct"])
        if review.get("refused") is not None:
            group["answerable_refusals" if answerable else "unanswerable_refusals"].append(
                review["refused"]
            )
        for fact in review.get("required_facts", []):
            if not isinstance(fact.get("fact"), str) or not fact["fact"].strip():
                raise ValueError("Required fact reviews need nonempty fact text")
            if fact.get("present") is not None and type(fact["present"]) is not bool:
                raise ValueError("Required fact values must be boolean or null")
            if fact.get("present") is not None:
                group["required_facts"].append(fact["present"])
        for claim in review.get("claims", []):
            if not isinstance(claim.get("text"), str) or not claim["text"].strip():
                raise ValueError("Claim reviews need nonempty claim text")
            if claim.get("citation_supported") is True and claim.get("supported") is False:
                raise ValueError("A citation-supported claim cannot be labelled unsupported")
            for key in ["supported", "cited", "citation_supported"]:
                if claim.get(key) is not None and type(claim[key]) is not bool:
                    raise ValueError("Claim review values must be boolean or null")
            if claim.get("citation_supported") is not None and claim.get("cited") is not True:
                raise ValueError("Citation support requires a cited claim")
            if claim.get("supported") is not None:
                group["support"].append(claim["supported"])
            if claim.get("cited") is not None:
                group["coverage"].append(claim["cited"])
            if claim.get("cited") is True and claim.get("citation_supported") is not None:
                group["citation_support"].append(claim["citation_supported"])
    output = {}
    for profile, g in groups.items():

        def mean(values):
            return sum(values) / len(values) if values else None

        output[profile] = {
            "completed_cases": g["completed"],
            "provider_or_reranker_errors": g["errors"],
            "reviewed_answerable_correctness": mean(g["correct"]),
            "reviewed_claim_faithfulness": mean(g["support"]),
            "reviewed_citation_precision": mean(g["citation_support"]),
            "reviewed_citation_coverage": mean(g["coverage"]),
            "reviewed_required_fact_coverage": mean(g["required_facts"]),
            "forbidden_source_cases": g["forbidden_source_cases"],
            "reviewed_unanswerable_refusal_rate": mean(g["unanswerable_refusals"]),
            "reviewed_answerable_false_refusal_rate": mean(g["answerable_refusals"]),
            "review_counts": {
                key: len(g[key])
                for key in [
                    "correct",
                    "support",
                    "coverage",
                    "citation_support",
                    "required_facts",
                    "unanswerable_refusals",
                    "answerable_refusals",
                ]
            },
        }
    return {
        "profiles": output,
        "quality_review_complete": bool(report["results"]) and not missing,
        "incomplete_review_rows": len({identity for identity, _ in missing}),
        "caveat": "Metrics cover only explicitly reviewed answers/claims. Null means not reviewed, not perfect or zero. Human labels are not an automatic proof of correctness.",
    }
