"""Route only clearly general assistant queries away from document search.

All ambiguous requests default to search; source and account access remain enforced by
the caller. Exact matching prevents a greeting attached to a document question from
accidentally bypassing retrieval.
"""

import re
from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class QueryRoute:
    kind: Literal["search", "conversation", "concept"]
    response: str = ""


SEARCH = QueryRoute("search")


def route_query(question: str) -> QueryRoute:
    text = re.sub(r"\s+", " ", question.strip().lower()).rstrip(" ?!.,")
    if re.fullmatch(
        r"(?:hi{1,5}|hello|hey|good morning|good afternoon|good evening|how are you(?: doing)?)", text
    ):
        return QueryRoute("conversation", "Hello! I'm ready to help you with your documents.")
    if re.fullmatch(r"(?:thanks|thank you|thank you very much|thanks a lot|great thanks)", text):
        return QueryRoute(
            "conversation",
            "You're welcome! Let me know if you have another question about your documents.",
        )
    if re.fullmatch(
        r"(?:help|what can you do|what do you do|what do you know|"
        r"what can you help(?: me)? with|how can you help(?: me)?|"
        r"how (?:do i|can i) use (?:you|this app|this assistant)|who are you)",
        text,
    ):
        return QueryRoute(
            "conversation",
            "I can help answer questions about your accessible documents and show supporting "
            "sources. Ask about a specific document or search across your available documents. "
            "You can open a cited source to check an answer.",
        )
    match = re.fullmatch(
        r"(?:what (?:is|are)|explain|define) (?:an? |the )?"
        r"(rag|retrieval augmented generation|embeddings?|citations?|document retrieval)",
        text.replace("retrieval-augmented", "retrieval augmented"),
    )
    if match:
        concept = match.group(1)
        fallback = {
            "rag": "Retrieval-augmented generation uses retrieved information to help an AI generate an answer.",
            "retrieval augmented generation": "Retrieval-augmented generation uses retrieved information to help an AI generate an answer.",
            "embedding": "An embedding represents text as numbers that can help compare its meaning with other text.",
            "embeddings": "Embeddings represent text as numbers that can help compare its meaning with other text.",
            "citation": "A citation points to a source that can be checked for the information used in an answer.",
            "citations": "Citations point to sources that can be checked for the information used in an answer.",
            "document retrieval": "Document retrieval finds passages relevant to a question so they can be used to answer it.",
        }
        return QueryRoute("concept", fallback[concept])
    return SEARCH
