"""Optional page-level visual descriptions, generated locally and marked as derived."""

import base64
from io import BytesIO

import httpx
import pypdfium2 as pdfium

from core.config import settings
from core.errors import InvalidDocument


def describe_pdf_pages(path):
    if not settings.OLLAMA_VISION_MODEL.strip():
        raise InvalidDocument("Visual extraction requires a configured local vision model")
    document = pdfium.PdfDocument(str(path))
    try:
        if len(document) > settings.VISUAL_MAX_PAGES:
            raise InvalidDocument("Document exceeds the visual extraction page limit")
        descriptions = []
        with httpx.Client(timeout=settings.PROVIDER_TIMEOUT_SECONDS) as client:
            for index in range(len(document)):
                page = document[index]
                try:
                    width, height = page.get_size()
                    scale = min(2.0, 1600 / max(width, height))
                    bitmap = page.render(scale=scale)
                    try:
                        image = bitmap.to_pil()
                        output = BytesIO()
                        image.save(output, format="PNG")
                    finally:
                        bitmap.close()
                finally:
                    page.close()
                try:
                    response = client.post(
                        settings.OLLAMA_BASE_URL.rstrip("/") + "/api/chat",
                        json={
                            "model": settings.OLLAMA_VISION_MODEL,
                            "stream": False,
                            "options": {"temperature": 0, "num_predict": 500},
                            "messages": [
                                {
                                    "role": "user",
                                    "content": "Describe this page, including any chart labels and values you can read. Do not guess unreadable values.",
                                    "images": [base64.b64encode(output.getvalue()).decode("ascii")],
                                }
                            ],
                        },
                    )
                    response.raise_for_status()
                    payload = response.json()
                    if payload.get("done_reason") == "length":
                        raise ValueError("Visual description was truncated")
                    content = payload["message"]["content"]
                    if not isinstance(content, str) or not content.strip() or len(content) > 10000:
                        raise ValueError("Invalid visual description")
                    descriptions.append(
                        "" if content.strip().upper() == "NO_VISUAL_CONTENT" else content.strip()
                    )
                except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
                    raise InvalidDocument(
                        "Visual extraction failed; check the configured local vision model"
                    ) from exc
        return descriptions
    finally:
        document.close()
