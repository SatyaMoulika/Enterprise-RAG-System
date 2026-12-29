"""Seed and benchmark a disposable medium-sized, multi-tenant RAG corpus.

This script refuses to run unless DATABASE_URL names an explicitly disposable
database (the database name must contain ``benchmark``). It creates only
``bench_*`` records and documents and never deletes data. Run once with
``--seed`` and again with ``--measure`` after queued ingestion has completed.
"""

import argparse
import concurrent.futures
import json
import os
import platform
import resource
import statistics
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def check_database_safety(database_url: str):
    parsed = urlparse(database_url)
    database = parsed.path.rsplit("/", 1)[-1].lower()
    if not database or "benchmark" not in database:
        raise SystemExit(
            "Refusing benchmark writes: DATABASE_URL database name must contain 'benchmark'. "
            "Use a dedicated disposable database such as rag_benchmark_medium."
        )


def percentile(values, pct):
    if not values:
        return None
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, round((pct / 100) * (len(ordered) - 1))))
    return round(ordered[index], 2)


def summarize(values):
    return {
        "count": len(values),
        "p50_ms": percentile(values, 50),
        "p95_ms": percentile(values, 95),
        "p99_ms": percentile(values, 99),
        "mean_ms": round(statistics.mean(values), 2) if values else None,
    }


def synthetic_document(topic: int, variant: int, paragraphs: int):
    """Generate varied policy content, unique per tenant and searchable by labels."""
    subjects = [
        (
            "leave",
            "Annual leave allowance",
            "Full-time staff receive 20 paid leave days yearly; up to 5 days carry over.",
        ),
        (
            "remote",
            "Remote work policy",
            "Remote work is allowed up to 2 days weekly with manager approval; onsite roles are excluded.",
        ),
        (
            "security",
            "Security incident response",
            "P1 incidents receive an initial response within 15 minutes; investigation records are retained 30 days.",
        ),
        (
            "expenses",
            "Equipment reimbursement",
            "Equipment reimbursement is capped at INR 5000 with a receipt; travel claims are capped at INR 2000.",
        ),
        (
            "backup",
            "Backup retention",
            "Encrypted database backups are kept for 90 days; application logs are kept for 30 days.",
        ),
        (
            "benefits",
            "Health benefit enrollment",
            "Employees may enroll in the health plan within 30 days of joining; dependants require proof of relationship.",
        ),
        (
            "procurement",
            "Purchase approvals",
            "Purchases above INR 25000 require department-head approval and a recorded purchase order.",
        ),
        (
            "office",
            "Office access",
            "The office is open from 9 AM to 6 PM on weekdays; after-hours access requires prior approval.",
        ),
    ]
    key, heading, fact = subjects[topic % len(subjects)]
    paragraphs_out = []
    for p in range(paragraphs):
        paragraphs_out.append(
            f"# {heading} — tenant {variant:02d}, record {topic:04d}, section {p + 1}\n"
            f"Policy reference BEN-{variant:02d}-{topic:04d}-{p + 1:02d}. {fact} "
            f"The policy applies to organization {variant:02d}. Questions about {key} "
            f"should cite this passage and preserve all stated limits and exceptions. "
            f"This is generated benchmark material and contains no real employee data."
        )
    return "\n\n".join(paragraphs_out)


def seed(args):
    from sqlalchemy import select

    from core.security import hash_password
    from database.session import SessionLocal
    from models.document_chunk import DocumentChunk  # noqa: F401
    from models.enterprise import Enterprise
    from models.user import User
    from schemas.document import DocumentAccess
    from services.document_service import DocumentService

    rows = []
    with SessionLocal() as db:
        for tenant in range(1, args.organizations + 1):
            name = f"bench_medium_{tenant:02d}"
            enterprise = db.scalar(select(Enterprise).where(Enterprise.name == name))
            if enterprise is None:
                enterprise = Enterprise(name=name)
                db.add(enterprise)
                db.flush()
            for role in ("admin", "employee"):
                email = f"bench-medium-{tenant:02d}-{role}@example.com"
                user = db.scalar(select(User).where(User.email == email))
                if user is None:
                    db.add(
                        User(
                            enterprise_id=enterprise.id,
                            name=f"Benchmark {role}",
                            email=email,
                            hashed_password=hash_password("Benchmark-Only-Password-2026!"),
                            role=role,
                        )
                    )
            db.commit()
            rows.append((tenant, enterprise.id))

    upload_dir = Path(os.environ.get("UPLOAD_DIR", "uploads"))
    upload_dir.mkdir(parents=True, exist_ok=True)
    manifest = []
    for tenant, enterprise_id in rows:
        for number in range(args.documents_per_org):
            title = f"bench_medium_{tenant:02d}_{number:04d}.txt"
            path = upload_dir / f"benchmark-{tenant:02d}-{number:04d}.txt"
            content = synthetic_document(number, tenant, args.paragraphs_per_document)
            path.write_text(content, encoding="utf-8")
            with path.open("rb") as source:
                with SessionLocal() as db:
                    doc = DocumentService.upload_document(
                        db,
                        enterprise_id,
                        SimpleNamespace(filename=title, file=source),
                        DocumentAccess(visibility="company"),
                        background=True,
                    )
                    manifest.append(
                        {
                            "tenant": tenant,
                            "document_id": doc.id,
                            "title": title,
                            "topic": number % 8,
                            "index_status": doc.index_status,
                        }
                    )
            path.unlink(missing_ok=True)

    result = {
        "created_at": datetime.now(UTC).isoformat(),
        "organizations": len(rows),
        "documents_per_org": args.documents_per_org,
        "documents_queued": len(manifest),
        "paragraphs_per_document": args.paragraphs_per_document,
        "manifest": manifest,
        "synthetic_questions": [
            {"question": "How many paid leave days are allowed each year?", "topic": 0},
            {
                "question": "How many days may staff work remotely and what approval is needed?",
                "topic": 1,
            },
            {"question": "What is the response time for a P1 incident?", "topic": 2},
            {"question": "What is the equipment reimbursement limit?", "topic": 3},
            {"question": "How long are encrypted backups retained?", "topic": 4},
            {"question": "What is the CEO's personal phone number?", "topic": None},
        ],
    }
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2) + "\n")
    print(f"Queued {len(manifest)} synthetic documents across {len(rows)} organizations.")
    print(f"Manifest: {out}; wait for all documents to reach ready before measuring.")


def measure(args):
    from core.config import settings

    base_url = args.base_url.rstrip("/")
    manifest = json.loads(Path(args.manifest).read_text())
    targets = []
    for tenant in range(1, manifest["organizations"] + 1):
        email = f"bench-medium-{tenant:02d}-employee@example.com"
        response = httpx.post(
            f"{base_url}/auth/login",
            json={"email": email, "password": "Benchmark-Only-Password-2026!"},
            timeout=args.timeout,
        )
        response.raise_for_status()
        token = response.json()["access_token"]
        targets.append((tenant, token))

    questions = manifest["synthetic_questions"]
    errors, latencies, status_counts, samples, retrieval_rows = [], [], {}, [], []
    cross_tenant_ids = []
    tenant_by_document = {item["document_id"]: item["tenant"] for item in manifest["manifest"]}
    start_all = time.perf_counter()

    def request(index):
        tenant, token = targets[index % len(targets)]
        question_row = questions[index % len(questions)]
        started = time.perf_counter()
        try:
            response = httpx.post(
                f"{base_url}/chat/generate",
                headers={"Authorization": f"Bearer {token}"},
                json={"question": question_row["question"]},
                timeout=args.timeout,
            )
            elapsed = (time.perf_counter() - started) * 1000
            if response.status_code >= 400:
                return {"error": response.status_code, "elapsed_ms": elapsed}
            body = response.json()
            relevant = {
                item["document_id"]
                for item in manifest["manifest"]
                if item["tenant"] == tenant and item["topic"] == question_row["topic"]
            }
            retrieved = list(
                dict.fromkeys(citation.get("document_id") for citation in body.get("citations", []))
            )
            return {
                "elapsed_ms": elapsed,
                "status": response.status_code,
                "citation_status": body.get("citation_status"),
                "answer_origin": body.get("answer_origin"),
                "tenant": tenant,
                "question_topic": question_row["topic"],
                "retrieved_document_ids": retrieved,
                "relevant_document_ids": sorted(relevant),
                "cross_tenant_document_ids": [
                    identity for identity in retrieved if tenant_by_document.get(identity) != tenant
                ],
            }
        except Exception as exc:
            return {
                "error": type(exc).__name__,
                "elapsed_ms": (time.perf_counter() - started) * 1000,
            }

    with concurrent.futures.ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        for result in pool.map(request, range(args.requests)):
            latencies.append(result["elapsed_ms"])
            if "error" in result:
                errors.append(result["error"])
            else:
                key = f"{result['citation_status']}:{result['answer_origin']}"
                status_counts[key] = status_counts.get(key, 0) + 1
                cross_tenant_ids.extend(result["cross_tenant_document_ids"])
                if result["question_topic"] is not None:
                    relevant = set(result["relevant_document_ids"])
                    retrieved = result["retrieved_document_ids"][:5]
                    retrieval_rows.append(
                        {
                            "precision_at_5": sum(item in relevant for item in retrieved) / 5,
                            "recall_at_5": (
                                sum(item in relevant for item in retrieved) / len(relevant)
                            )
                            if relevant
                            else 0,
                            "relevant_count": len(relevant),
                            "retrieved_relevant": sum(item in relevant for item in retrieved),
                        }
                    )
            if len(samples) < 20:
                samples.append(result)
    elapsed = time.perf_counter() - start_all
    report = {
        "created_at": datetime.now(UTC).isoformat(),
        "base_url": base_url,
        "requests": args.requests,
        "concurrency": args.concurrency,
        "wall_seconds": round(elapsed, 3),
        "throughput_requests_per_second": round((args.requests - len(errors)) / elapsed, 3),
        "end_to_end_latency": summarize(latencies),
        "error_count": len(errors),
        "errors_by_type": {str(e): errors.count(e) for e in set(errors)},
        "response_categories": status_counts,
        "tenant_isolation": {
            "cross_tenant_citation_count": len(cross_tenant_ids),
            "passed": len(cross_tenant_ids) == 0,
        },
        "retrieval_quality": {
            "labeled_answerable_responses": len(retrieval_rows),
            "mean_precision_at_5": round(
                statistics.mean(row["precision_at_5"] for row in retrieval_rows), 4
            )
            if retrieval_rows
            else None,
            "mean_recall_at_5": round(
                statistics.mean(row["recall_at_5"] for row in retrieval_rows), 4
            )
            if retrieval_rows
            else None,
            "unsupported_response_count": sum(
                1
                for index in range(args.requests)
                if questions[index % len(questions)]["topic"] is None
            ),
            "unsupported_no_context_count": status_counts.get("no_context:no_context", 0),
            "definition": "Metrics use cited distinct document IDs as retrieved items; precision denominator is 5. Synthetic labels map each generated document to one policy topic.",
        },
        "sample_responses": samples,
        "note": "End-to-end HTTP timings include app work; inspect application logs for stage timings.",
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "cpu_count": os.cpu_count(),
            "process_max_rss_kb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
            "embedding_backend": settings.EMBEDDING_BACKEND,
            "embedding_model": settings.EMBEDDING_MODEL,
            "embedding_revision_pinned": bool(settings.EMBEDDING_REVISION),
            "chat_model": settings.OLLAMA_CHAT_MODEL,
            "retrieval_strategy": settings.RETRIEVAL_STRATEGY,
            "reranker_mode": settings.RERANKER_MODE,
            "retrieval_candidates": settings.RETRIEVAL_CANDIDATES,
            "retrieval_top_k": settings.RETRIEVAL_TOP_K,
        },
    }
    out = Path(args.report)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({k: v for k, v in report.items() if k != "sample_responses"}, indent=2))
    print(f"Report: {out}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    seed_parser = sub.add_parser(
        "seed", help="Create benchmark-only tenants, users and queued documents"
    )
    seed_parser.add_argument("--organizations", type=int, default=3)
    seed_parser.add_argument("--documents-per-org", type=int, default=100)
    seed_parser.add_argument("--paragraphs-per-document", type=int, default=3)
    seed_parser.add_argument("--output", default=".benchmark/medium-manifest.json")
    run_parser = sub.add_parser("measure", help="Run authenticated concurrent end-to-end requests")
    run_parser.add_argument("--manifest", default=".benchmark/medium-manifest.json")
    run_parser.add_argument("--base-url", default="http://127.0.0.1:8001")
    run_parser.add_argument("--requests", type=int, default=60)
    run_parser.add_argument("--concurrency", type=int, default=3)
    run_parser.add_argument("--timeout", type=float, default=120)
    run_parser.add_argument("--report", default=".benchmark/medium-baseline.json")
    args = parser.parse_args()

    from core.config import settings

    check_database_safety(settings.DATABASE_URL)
    if args.command == "seed":
        if min(args.organizations, args.documents_per_org, args.paragraphs_per_document) < 1:
            parser.error("seed sizes must be positive")
        seed(args)
    else:
        if args.requests < 1 or args.concurrency < 1:
            parser.error("requests and concurrency must be positive")
        measure(args)


if __name__ == "__main__":
    main()
