import logging
import re
from datetime import UTC, datetime
from time import perf_counter

from core.chat_trace import write_chat_trace
from core.config import settings
from core.errors import ProviderUnavailable
from services.answer_validation import UNVERIFIED_ANSWER, citation_check
from services.document_access import require_document_read_access
from services.generation_protocol import NO_CONTEXT_ANSWER
from services.llm_service import LLMService
from services.personal_document_service import (
    account_question,
    identity_answer,
    resolve_personal_document,
)
from services.prompt_service import PromptService
from services.query_router import route_query
from services.retrieval_service import RetrievalService
from services.salary_calculator import salary_answer

logger = logging.getLogger("uvicorn.error")


class ChatService:
    @staticmethod
    def _log_response(
        question,
        response,
        *,
        trace_context,
        retrieved_chunks=(),
        retrieval_query=None,
        timings_ms=None,
        initial_generated_answer=None,
        citation_validation=None,
        citation_repair_attempted=False,
        citation_repaired=False,
        financial_review_passed=None,
    ):
        trace = {
            "timestamp": datetime.now(UTC).isoformat(),
            "request_id": trace_context["request_id"],
            "enterprise_id": trace_context["enterprise_id"],
            "user_id": trace_context["user_id"],
            "document_id": trace_context["document_id"],
            "question": question,
            "retrieval_query": retrieval_query,
            "answer": response.get("answer", ""),
            "initial_generated_answer": initial_generated_answer,
            "answer_origin": response.get("answer_origin", "no_context"),
            "citation_status": response.get("citation_status", "no_context"),
            "citations": response.get("citations", []),
            "retrieved_chunks": [
                {
                    "rank": rank,
                    **{
                        key: chunk[key]
                        for key in (
                            "document_id",
                            "title",
                            "chunk_index",
                            "chunk_end_index",
                            "page_start",
                            "page_end",
                            "section",
                            "dense_score",
                            "lexical_score",
                            "chunk_text",
                        )
                        if key in chunk
                    },
                }
                for rank, chunk in enumerate(retrieved_chunks, start=1)
            ],
            "configuration": {
                "chat_model": settings.OLLAMA_CHAT_MODEL,
                "embedding_backend": settings.EMBEDDING_BACKEND,
                "embedding_model": settings.EMBEDDING_MODEL,
                "retrieval_strategy": settings.RETRIEVAL_STRATEGY,
                "retrieval_candidates": settings.RETRIEVAL_CANDIDATES,
                "retrieval_top_k": settings.RETRIEVAL_TOP_K,
                "retrieval_min_similarity": settings.RETRIEVAL_MIN_SIMILARITY,
                "retrieval_neighbors": settings.RETRIEVAL_NEIGHBORS,
                "retrieval_max_document_chunks": settings.RETRIEVAL_MAX_DOCUMENT_CHUNKS,
            },
            "generation_review": {
                "citation_validation": citation_validation,
                "citation_repair_attempted": citation_repair_attempted,
                "citation_repaired": citation_repaired,
                "financial_review_passed": financial_review_passed,
            },
            "timings_ms": {
                **(timings_ms or {}),
                "total_ms": round((perf_counter() - trace_context["started_at"]) * 1000, 1),
            },
        }
        write_chat_trace(trace)
        logger.info(
            "rag_response request_id=%s answer_origin=%s citation_status=%s question=%r answer=%r",
            trace_context["request_id"] or "-",
            response.get("answer_origin", "no_context"),
            response.get("citation_status", "no_context"),
            question,
            response.get("answer", ""),
        )
        return response

    @classmethod
    def ask(
        cls,
        question,
        enterprise_id,
        db,
        user=None,
        document_id=None,
        review_trace=None,
        previous_questions=None,
        request_id=None,
    ):
        request_started = perf_counter()
        trace_context = {
            "request_id": request_id,
            "enterprise_id": enterprise_id,
            "user_id": getattr(user, "id", None),
            "document_id": document_id,
            "started_at": request_started,
        }
        if document_id is not None:
            # Reject stale or forbidden selections before identity/personal routing.
            require_document_read_access(db, document_id, enterprise_id, user)
        previous_questions = previous_questions or []
        if re.search(r"\b(?:previous|previously|earlier|last)\b", question, re.I) and re.search(
            r"\b(?:question|ask|asked)\b", question, re.I
        ):
            return cls._log_response(
                question,
                {
                    "answer": f"Your previous question was: {previous_questions[-1]}"
                    if previous_questions
                    else "There is no previous question in this conversation.",
                    "sources": [],
                    "citations": [],
                    "answer_origin": "conversation_context",
                    "citation_status": "not_applicable",
                },
                trace_context=trace_context,
            )
        account_response = identity_answer(question, user)
        if account_response is not None:
            return cls._log_response(
                question,
                {
                    "answer": account_response,
                    "sources": [],
                    "citations": [],
                    "answer_origin": "account_context",
                    "citation_status": "not_applicable",
                },
                trace_context=trace_context,
            )
        route = route_query(question)
        if route.kind != "search":
            answer = route.response
            if route.kind == "concept":
                try:
                    answer = LLMService.explain_document_concept(question)
                except ProviderUnavailable:
                    pass
            return cls._log_response(
                question,
                {
                    "answer": answer,
                    "sources": [],
                    "citations": [],
                    "answer_origin": "assistant_context",
                    "citation_status": "not_applicable",
                },
                trace_context=trace_context,
            )
        personal = resolve_personal_document(question, enterprise_id, db, user, document_id)
        if personal is not None:
            if personal.message:
                return cls._log_response(
                    question,
                    {
                        "answer": personal.message,
                        "sources": [],
                        "citations": [],
                        "answer_origin": "account_context",
                        "citation_status": "not_applicable",
                    },
                    trace_context=trace_context,
                )
            document_id = personal.document_id
            trace_context["document_id"] = document_id
        generation_question = (
            account_question(question, user, document_id) if personal is not None else question
        )
        document_questions = [q for q in previous_questions if route_query(q).kind == "search"]
        followup = document_questions and re.match(
            r"^\s*(?:and\b|what about\b|how about\b|what (?:is|are) (?:that|it|those|their)\b|(?:does|is|are) (?:it|that|this|those)\b)",
            question,
            re.I,
        )
        retrieval_question = f"{document_questions[-1]}\n{question}" if followup else question
        if followup:
            generation_question = (
                f"Previous user question (context only): {document_questions[-1]}\n"
                f"Current question: {generation_question}"
            )
        retrieval_started = perf_counter()
        chunks = RetrievalService.retrieve(
            question=retrieval_question,
            enterprise_id=enterprise_id,
            db=db,
            user=user,
            document_id=document_id,
            context_question=generation_question,
        )
        retrieval_ms = (perf_counter() - retrieval_started) * 1000
        if not chunks:
            logger.info(
                "rag_stage stage=answer outcome=no_context elapsed_ms=%.1f",
                retrieval_ms,
            )
            return cls._log_response(
                question,
                {
                    "answer": NO_CONTEXT_ANSWER,
                    "sources": [],
                    "citations": [],
                },
                trace_context=trace_context,
                retrieved_chunks=chunks,
                retrieval_query=retrieval_question,
                timings_ms={"retrieval_ms": round(retrieval_ms, 1)},
            )
        calculation = (
            salary_answer(
                question,
                chunks,
                personal.subject_name
                if personal is not None and personal.subject_name
                else getattr(user, "name", None),
            )
            if settings.FINANCIAL_CALCULATIONS_ENABLED
            else None
        )
        generation_started = perf_counter()
        answer = (
            calculation["answer"]
            if calculation is not None
            else LLMService.generate(
                question=generation_question, context=PromptService.build_context(chunks)
            )
        )
        validation = citation_check(answer, len(chunks))
        original_answer = answer
        repaired = False
        revision_attempted = calculation is None and not validation["valid"]
        if calculation is None and not validation["valid"]:
            try:
                revised = LLMService.repair_citations(
                    generation_question, PromptService.build_context(chunks), answer
                )
                if isinstance(revised, str) and revised.strip():
                    answer = revised
                    validation = citation_check(answer, len(chunks))
                    repaired = True
            except (ProviderUnavailable, ValueError):
                pass
        if review_trace is not None:
            review_trace.update(
                initial_generated_answer=original_answer,
                generated_answer=answer,
                citation_revision_attempted=revision_attempted,
                citation_revised=repaired,
                citation_validation=validation,
            )
        if calculation is None and not validation["valid"]:
            answer = UNVERIFIED_ANSWER
        generation_ms = (perf_counter() - generation_started) * 1000
        logger.info(
            "rag_stage stage=generation answer_origin=%s citation_repair=%s elapsed_ms=%.1f",
            "deterministic_salary" if calculation is not None else "model",
            repaired,
            generation_ms,
        )
        financial_review = None
        financial_review_started = None
        if (
            calculation is None
            and validation["valid"]
            and validation["markers"]
            and re.search(
                r"\b(?:revenue|sales|profit|income|margin|arr|financial)\b", question, re.I
            )
            and re.search(r"\d", re.sub(r"\[\d+\]", "", answer))
        ):
            financial_review_started = perf_counter()
            try:
                financial_review = LLMService.review_financial_answer(
                    generation_question, PromptService.build_context(chunks), answer
                )
            except (ProviderUnavailable, ValueError):
                financial_review = False
            if not financial_review:
                answer = (
                    "I could not verify the financial comparison against the retrieved excerpts. "
                    "Please inspect the sources or ask about a specific metric and period."
                )
            if review_trace is not None:
                review_trace["financial_review_passed"] = financial_review
        return cls._log_response(
            question,
            {
                "answer": answer,
                "sources": list(dict.fromkeys(c["document_id"] for c in chunks)),
                "citations": [
                    {
                        "document_id": c["document_id"],
                        "title": c["title"],
                        "chunk_index": c["chunk_index"],
                        "excerpt": c["chunk_text"],
                        "marker": marker,
                        **{
                            key: c[key]
                            for key in (
                                "page_start",
                                "page_end",
                                "section",
                                "chunk_end_index",
                                "dense_score",
                                "lexical_score",
                            )
                            if key in c
                        },
                    }
                    for marker, c in enumerate(chunks, 1)
                ],
                "citation_status": "unverified"
                if financial_review is False
                else "not_applicable"
                if calculation is not None and not validation["markers"]
                else "valid"
                if validation["valid"]
                else "invalid",
                "answer_origin": "deterministic_salary" if calculation is not None else "model",
            },
            trace_context=trace_context,
            retrieved_chunks=chunks,
            retrieval_query=retrieval_question,
            timings_ms={
                "retrieval_ms": round(retrieval_ms, 1),
                "generation_ms": round(generation_ms, 1),
                "financial_review_ms": (
                    round((perf_counter() - financial_review_started) * 1000, 1)
                    if financial_review_started is not None
                    else None
                ),
            },
            initial_generated_answer=original_answer,
            citation_validation=validation,
            citation_repair_attempted=revision_attempted,
            citation_repaired=repaired,
            financial_review_passed=financial_review,
        )
