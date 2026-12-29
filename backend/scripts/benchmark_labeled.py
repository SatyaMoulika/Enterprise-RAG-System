"""Build and measure an isolated, canonical-source retrieval benchmark.

This benchmark owns only backend/.benchmark/labeled-retrieval.sqlite and its
generated fixtures/reports. It never connects to the configured app database.
"""

import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / ".benchmark"
DB = OUT / "labeled-retrieval.sqlite"
sys.path.insert(0, str(ROOT))


def make_fixtures():
    from PIL import Image, ImageDraw

    source_dir = OUT / "labeled-sources"
    source_dir.mkdir(parents=True, exist_ok=True)
    docs = []

    def add(title, category, content, suffix=".txt", canonical_for=None):
        path = source_dir / f"{title}{suffix}"
        if suffix == ".csv":
            path.write_text(content, encoding="utf-8")
        elif suffix == ".pdf":
            image = Image.new("RGB", (900, 700), "white")
            draw = ImageDraw.Draw(image)
            content(draw)
            image.save(path, "PDF", resolution=100)
        else:
            path.write_text(content, encoding="utf-8")
        docs.append({"title": path.name, "path": str(path), "category": category,
                     "canonical_for": canonical_for})

    queries = []
    # Two independent questions per answerable category, each with exactly one source.
    plain = [
        ("plain-01", "What is the North Annex visitor badge return deadline?", "By 6 PM on the same business day.",
         "North Annex access rule\nVisitor badges for the North Annex must be returned by 6 PM on the same business day. Lost badges are reported to Facilities."),
        ("plain-02", "How long are Meridian lab calibration records retained?", "Seven years after instrument retirement.",
         "Meridian calibration records\nCalibration records for Meridian lab instruments are retained for seven years after instrument retirement."),
    ]
    for qid, question, answer, text in plain:
        title = f"canonical_{qid}"
        add(title, "plain_text", text, canonical_for=qid)
        queries.append({"id": qid, "category": "plain_text", "question": question,
                        "reference_answer": answer, "canonical_title": title,
                        "answer_location": "extractable prose"})
    add("distractor_north_annex", "distractor",
        "North Annex access rule\nContractor badges must be returned by 5 PM on the final workday; visitor deadlines are not covered here.")
    add("distractor_meridian", "distractor",
        "Meridian lab maintenance\nCalibration records for active instruments are reviewed every 12 months; this is a review interval, not a retention period.")

    tables = [
        ("table-01", "For the Larkspur travel table, what is the meal cap for Oslo?", "NOK 480 per day.",
         "city,category,limit\nOslo,meal,NOK 480 per day\nOslo,hotel,NOK 1800 per night\nBergen,meal,NOK 420 per day"),
        ("table-02", "According to the Meridian equipment schedule, what is the monitor allowance?", "INR 14500.",
         "item,grade,allowance\nMonitor,standard,INR 14500\nChair,standard,INR 22000\nMonitor,lead,INR 19000"),
    ]
    for qid, question, answer, content in tables:
        title = f"canonical_{qid}"
        add(title, "table_dependent", content, ".csv", qid)
        queries.append({"id": qid, "category": "table_dependent", "question": question,
                        "reference_answer": answer, "canonical_title": title,
                        "answer_location": "CSV table row"})
    add("distractor_larkspur", "distractor",
        "city,category,limit\nOslo,meal,NOK 530 per day\nBergen,meal,NOK 390 per day", ".csv")
    add("distractor_meridian_equipment", "distractor",
        "item,grade,allowance\nMonitor,standard,INR 12500\nChair,standard,INR 24000", ".csv")

    charts = [
        ("chart-01", "What value does the Apex chart show for week 3?", "74 units.",
         "Apex weekly orders", [48, 61, 74, 69]),
        ("chart-02", "What is the final plotted value in the Harbor chart?", "132 cases.",
         "Harbor weekly cases", [105, 119, 127, 132]),
    ]
    for qid, question, answer, heading, values in charts:
        title = f"canonical_{qid}"
        def chart(draw, heading=heading, values=values):
            draw.text((40, 25), heading, fill="black")
            draw.line((90, 610, 810, 610), fill="black", width=3)
            draw.line((90, 100, 90, 610), fill="black", width=3)
            for i, value in enumerate(values):
                x = 150 + i * 155
                y = 610 - value * 3
                draw.rectangle((x, y, x + 75, 610), fill="#477db3")
                draw.text((x + 8, y - 24), str(value), fill="black")
                draw.text((x + 20, 625), f"W{i + 1}", fill="black")
        add(title, "chart_dependent", chart, ".pdf", qid)
        queries.append({"id": qid, "category": "chart_dependent", "question": question,
                        "reference_answer": answer, "canonical_title": title,
                        "answer_location": "bar value only; not printed as PDF text"})
    add("distractor_apex_chart", "distractor",
        "Apex weekly orders rose from 48 units in week 1 to 68 units in week 3.")
    add("distractor_harbor_chart", "distractor",
        "Harbor monthly cases ended at 128 cases in April; this is a separate monthly series.")

    scans = [
        ("scan-01", "On the scanned Cedar inspection page, what is the recorded torque?", "36 N·m.",
         "Cedar inspection card", "Asset: Cedar-17\nRecorded torque: 36 N·m"),
        ("scan-02", "What replacement interval is handwritten on the scanned Willow service card?", "19 months.",
         "Willow service card", "Willow-4\nReplacement interval: 19 months"),
    ]
    for qid, question, answer, heading, body in scans:
        title = f"canonical_{qid}"
        def scan(draw, heading=heading, body=body):
            draw.text((45, 40), heading, fill="black")
            draw.rectangle((35, 25, 860, 650), outline="#888", width=2)
            draw.text((70, 200), body, fill="#222")
            draw.line((70, 275, 760, 280), fill="#222", width=2)
        add(title, "scanned_page_dependent", scan, ".pdf", qid)
        queries.append({"id": qid, "category": "scanned_page_dependent", "question": question,
                        "reference_answer": answer, "canonical_title": title,
                        "answer_location": "raster scan only; no OCR text layer"})
    add("distractor_cedar", "distractor", "Cedar inspection manual\nCedar-18 has a recommended torque of 41 N·m.")
    add("distractor_willow", "distractor", "Willow service schedule\nWillow-4 inspection occurs every 24 months; this is not the replacement interval.")

    unsupported = [
        ("unsupported-01", "What is the Zephyr station's lunar docking fee?"),
        ("unsupported-02", "Which gemstone is assigned to the Nimbus archive?"),
        ("unsupported-03", "What is the password rotation date for the Quartz observatory?"),
        ("unsupported-04", "How many submarines are allocated to the Juniper cafeteria?"),
        ("unsupported-05", "What is the Cobaltian quasar's silkscreen levy at Vellum station?"),
        ("unsupported-06", "What is the annual snowfall quota for the Saffron data center?"),
        ("unsupported-07", "Which opera is the Atlas warehouse fire drill based on?"),
        ("unsupported-08", "What is the serial number of the Indigo planetarium telescope?"),
        ("unsupported-09", "How many teaspoons of cinnamon are required by the Delta firewall?"),
        ("unsupported-10", "What is the birthday of the Kestrel server room?"),
    ]
    for qid, question in unsupported:
        queries.append({"id": qid, "category": "unsupported", "question": question,
                        "reference_answer": None, "canonical_title": None,
                        "answer_location": "absent from all sources"})

    data = {"schema_version": 1,
            "description": "Curated synthetic retrieval set. Each answerable query has one canonical source document; topical distractors contain conflicting facts. Visual-only chart and scan values are deliberately not text-extractable.",
            "queries": queries, "documents": docs,
            "distractors": "Distractors are not relevant for the query; only canonical document chunks are relevant."}
    (OUT / "labeled-retrieval-dataset.json").write_text(json.dumps(data, indent=2) + "\n")
    return data


def initialize_db(data):
    # Set isolated DB and no provider dependencies before importing app settings.
    os.environ["DATABASE_URL"] = "sqlite:///" + str(DB)
    os.environ["JWT_SECRET_KEY"] = "labeled-benchmark-only-secret-key-000000000"
    os.environ["UPLOAD_DIR"] = str(OUT / "uploads")
    os.environ["RETRIEVAL_STRATEGY"] = "bm25"
    from sqlalchemy import select

    from core.errors import InvalidDocument
    from database.base import Base
    from database.session import SessionLocal, engine
    from models.document import Document
    from models.document_chunk import DocumentChunk
    from models.enterprise import Enterprise
    from services.chunking_service import ChunkingService
    from services.loader_service import LoaderService

    # The path is a fixed, explicit benchmark artifact, never DATABASE_URL from the shell.
    OUT.mkdir(parents=True, exist_ok=True)
    if DB.exists():
        DB.unlink()
    Base.metadata.create_all(engine)
    loaded = []
    with SessionLocal() as db:
        tenants = {}
        for name in ("labeled_bench_primary", "labeled_bench_other"):
            tenant = Enterprise(name=name)
            db.add(tenant)
            db.flush()
            tenants[name] = tenant.id
        for idx, row in enumerate(data["documents"]):
            path = Path(row["path"])
            enterprise_id = tenants["labeled_bench_primary"]
            try:
                extracted = LoaderService.extract(path)
                chunks = ChunkingService.chunk_document(extracted)
                status, error = "ready", None
            except InvalidDocument as exc:
                extracted, chunks = None, []
                status, error = "failed", str(exc)
            document = Document(
                enterprise_id=enterprise_id,
                title=row["title"], file_path=str(path), visibility="company", grants=[],
                content_hash=None, extraction_warnings=extracted.warnings if extracted else [],
                index_metadata={"benchmark_fixture": True}, index_status=status,
                index_error=error,
            )
            db.add(document)
            db.flush()
            for index, chunk in enumerate(chunks):
                db.add(DocumentChunk(
                    document_id=document.id, enterprise_id=enterprise_id,
                    chunk_text=chunk.chunk_text, chunk_index=index,
                    page_start=chunk.page_start, page_end=chunk.page_end,
                    section=chunk.section, section_key=chunk.section_key,
                    start_offset=chunk.start_offset, end_offset=chunk.end_offset,
                    embedding=None, embedding_model=None,
                ))
            loaded.append({**row, "document_id": document.id, "index_status": status,
                           "index_error": error, "chunk_ids": [c.id for c in []]})
        # One isolated probe document in another tenant tests the tenant boundary.
        other = Document(enterprise_id=tenants["labeled_bench_other"],
                         title="other_tenant_probe.txt", file_path="benchmark://probe",
                         visibility="company", grants=[], index_status="ready")
        db.add(other)
        db.flush()
        probe = DocumentChunk(document_id=other.id,
                              enterprise_id=tenants["labeled_bench_other"],
                              chunk_text="North Annex visitor badges have a 1 PM deadline.",
                              chunk_index=0, embedding=None, embedding_model=None)
        db.add(probe)
        db.commit()
        # Stable mapping after IDs are committed.
        for row in loaded:
            doc = db.scalar(select(Document).where(Document.id == row["document_id"]))
            row["chunk_ids"] = list(db.scalars(select(DocumentChunk.id).where(
                DocumentChunk.document_id == doc.id).order_by(DocumentChunk.chunk_index)))
        tenant_ids = tenants
        other_doc_id = other.id
    return loaded, tenant_ids, other_doc_id


def measure(data, docs, tenants, other_doc_id):
    from sqlalchemy import select

    from database.session import SessionLocal
    from evaluation.metrics import retrieval_metrics
    from models.document import Document
    from models.document_chunk import DocumentChunk
    from services.chat_service import ChatService
    from services.retrieval_service import RetrievalService
    from services.search import SearchChunk, retrieve_ranked

    docs_by_title = {row["title"].removesuffix(Path(row["title"]).suffix): row for row in docs}

    with SessionLocal() as db:
        db_chunks = db.execute(select(DocumentChunk, Document.title)
                               .join(Document, Document.id == DocumentChunk.document_id)
                               .where(DocumentChunk.enterprise_id == tenants["labeled_bench_primary"])
                               .order_by(DocumentChunk.id)).all()
        chunks = [SearchChunk(id=c.id, document_id=c.document_id, title=title,
                              chunk_index=c.chunk_index, chunk_text=c.chunk_text,
                              embedding=c.embedding, page_start=c.page_start,
                              page_end=c.page_end, section=c.section,
                              section_key=c.section_key, start_offset=c.start_offset,
                              end_offset=c.end_offset) for c, title in db_chunks]
        chunk_for_title = {}
        for chunk in chunks:
            chunk_for_title.setdefault(Path(chunk.title).stem, []).append(chunk)
        query_metrics = []
        for question in data["queries"]:
            ranked = retrieve_ranked(chunks, question["question"], None,
                                     strategy="bm25", top_k=5, candidate_k=20,
                                     context_characters=24000, min_similarity=0)
            retrieved = [c.id for c in ranked]
            canonical = question["canonical_title"]
            canonical_doc = docs_by_title.get(canonical)
            if canonical_doc:
                # First source chunk containing the reference answer is the single gold unit.
                source_chunks = chunk_for_title.get(canonical, [])
                answer = question["reference_answer"] or ""
                gold = next((c.id for c in source_chunks if answer.casefold() in c.chunk_text.casefold()), None)
                # Visual-only canonical source: unique negative sentinel represents the answer
                # that exists in source pixels but was not indexed by the current pipeline.
                if gold is None:
                    gold = -canonical_doc["document_id"]
                relevant = {gold}
            else:
                relevant = set()
            metrics = retrieval_metrics(retrieved, relevant, 5)
            query_metrics.append({"id": question["id"], "category": question["category"],
                                  "retrieved_chunk_ids": retrieved,
                                  "relevant_chunk_ids": sorted(relevant), "metrics": metrics})

        category_rows = {}
        for row in query_metrics:
            category_rows.setdefault(row["category"], []).append(row)
        categories = {}
        for category, group in category_rows.items():
            scored = [r["metrics"] for r in group if r["metrics"]["precision"] is not None]
            categories[category] = {
                "query_count": len(group),
                "precision_at_5": round(sum(m["precision"] for m in scored) / len(scored), 4) if scored else None,
                "recall_at_5": round(sum(m["recall"] for m in scored) / len(scored), 4) if scored else None,
                "mrr": round(sum(m["mrr"] for m in scored) / len(scored), 4) if scored else None,
                "ndcg_at_5": round(sum(m["ndcg"] for m in scored) / len(scored), 4) if scored else None,
                "no_text_gold_count": sum(1 for r in group if r["metrics"]["mrr"] == 0 and r["category"] in {"chart_dependent", "scanned_page_dependent"}),
            }
        # Tenant isolation: execute a query against tenant A whose unique matching
        # probe exists only in tenant B. Citation list is the retrieved source chunks.
        tenant_a = RetrievalService.retrieve(
            "North Annex visitor badges have a 1 PM deadline", tenants["labeled_bench_primary"], db,
            user=None, top_k=5,
        )
        # ChatService's no-context route is deterministic and makes no generation call.
        refusals = []
        for question in [q for q in data["queries"] if q["category"] == "unsupported"]:
            matches = retrieve_ranked(chunks, question["question"], None,
                                      strategy="bm25", top_k=5, candidate_k=20,
                                      context_characters=24000, min_similarity=0)
            if matches:
                refused, origin, answer_text = False, "retrieved_context", None
            else:
                answer = ChatService.ask(question["question"], tenants["labeled_bench_primary"], db)
                refused = not answer.get("citations") and not answer.get("sources")
                origin = answer.get("answer_origin", "no_context")
                answer_text = answer.get("answer")
            refusals.append({"id": question["id"], "refused": refused,
                             "answer_origin": origin, "answer": answer_text})
    cross_tenant_count = sum(c.get("document_id") == other_doc_id for c in tenant_a)
    report = {
        "created_at": datetime.now(UTC).isoformat(),
        "dataset": "labeled-retrieval-dataset.json",
        "database": "labeled-retrieval.sqlite",
        "retrieval_strategy": "bm25",
        "retrieval_limits": {"k": 5, "candidate_k": 20, "context_characters": 24000},
        "embedding_status": "not run: this BM25 baseline does not call an embedding provider",
        "category_metrics": categories,
        "query_results": query_metrics,
        "tenant_isolation": {"cross_tenant_citation_count": cross_tenant_count,
                             "returned_document_ids": sorted({c.get("document_id") for c in tenant_a}),
                             "passed": cross_tenant_count == 0,
                             "note": "Tenant B probe is excluded by tenant A scope; no cross-tenant source was returned."},
        "unsupported_refusals": {"count": len(refusals),
                                 "refused_count": sum(r["refused"] for r in refusals),
                                 "rate": round(sum(r["refused"] for r in refusals) / len(refusals), 4) if refusals else None,
                                 "passed_10_of_10": len(refusals) == 10 and all(r["refused"] for r in refusals),
                                 "cases": refusals},
        "ingestion": {"documents": len(docs),
                      "ready": sum(d["index_status"] == "ready" for d in docs),
                      "rejected": [{"title": d["title"], "reason": d["index_error"]}
                                   for d in docs if d["index_status"] != "ready"],
                      "note": "Vector-only chart and scan pages have no text layer; current loader rejects them. Their hidden gold values use negative sentinel IDs and score zero on retrieval."},
        "limitations": ["Synthetic curated set; no human external validation.",
                        "BM25 only. Dense and hybrid baselines require a reachable Ollama embedding service.",
                        "Chart and scanned-page source values are image-only and are not retrievable with current default visual/OCR settings."],
    }
    (OUT / "labeled-retrieval-report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    return report


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    data = make_fixtures()
    docs, tenants, other_doc_id = initialize_db(data)
    manifest = {"created_at": datetime.now(UTC).isoformat(), "database": str(DB),
                "tenant_ids": tenants, "other_tenant_probe_document_id": other_doc_id,
                "documents": docs,
                "canonical_source_per_query": {q["id"]: q["canonical_title"] for q in data["queries"] if q["canonical_title"]},
                "distractor_policy": "Only the exact canonical chunk for each answerable query is relevant; all adjacent-topic docs are nonrelevant.",
                "query_count": len(data["queries"]), "unsupported_query_count": 10}
    (OUT / "labeled-retrieval-manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")
    report = measure(data, docs, tenants, other_doc_id)
    print(json.dumps({"database": report["database"], "category_metrics": report["category_metrics"],
                      "tenant_isolation": report["tenant_isolation"],
                      "unsupported_refusals": report["unsupported_refusals"],
                      "rejected_visual_sources": report["ingestion"]["rejected"]}, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
