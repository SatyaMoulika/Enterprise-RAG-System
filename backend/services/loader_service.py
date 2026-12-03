import csv
import textwrap
from dataclasses import dataclass, field
from pathlib import Path

import pdfplumber
from pypdf import PdfReader

from core.config import settings
from core.errors import InvalidDocument, UploadTooLarge
from services.pdf_text import normalize_pdf_text


@dataclass(frozen=True)
class SourcePage:
    number: int | None
    text: str


@dataclass
class ExtractedDocument:
    pages: list[SourcePage]
    warnings: list[str] = field(default_factory=list)

    @property
    def text(self):
        return "\n\n".join(page.text for page in self.pages)


class LoaderService:
    SUPPORTED_EXTENSIONS = (".pdf", ".txt", ".md", ".csv", ".tsv")

    @staticmethod
    def _delimited_text(path):
        delimiter = "\t" if path.suffix.lower() == ".tsv" else ","
        lines = []
        length = 0
        with path.open(encoding="utf-8-sig", newline="") as source:
            reader = csv.reader(source, delimiter=delimiter, strict=True)
            headers = next(reader, None)
            if not headers or not any(cell.strip() for cell in headers):
                raise InvalidDocument("The file needs a header row")
            for row in reader:
                if len(row) != len(headers):
                    raise InvalidDocument(
                        "Each row must have the same number of columns as the header"
                    )
                fields = [
                    f"{header.strip() or f'Column {index + 1}'}: {cell.strip()}"
                    for index, (header, cell) in enumerate(zip(headers, row, strict=True))
                    if cell.strip()
                ]
                if fields:
                    line = "; ".join(fields) + "."
                    length += len(line) + 2
                    if length > settings.MAX_TEXT_CHARACTERS:
                        raise UploadTooLarge("Extracted document exceeds the text limit")
                    lines.append(line)
        return "\n\n".join(lines)

    @staticmethod
    def _visual_text(description):
        """Repeat the derived-content label so separately retrieved units retain it."""
        label = "Machine-generated visual description; verify against the original page: "
        parts = textwrap.wrap(
            description, width=250, break_long_words=False, break_on_hyphens=False
        )
        return "\n\n".join(label + part for part in parts)

    @staticmethod
    def _table_text(page):
        """Represent rows with headers repeated so chunk boundaries retain relationships."""
        rows = []
        for table_number, table in enumerate(page.extract_tables(), 1):
            if not table or len(table) < 2:
                continue
            headers = [" ".join((cell or "").split()) for cell in table[0]]
            if not any(headers):
                continue
            for row in table[1:]:
                fields = [
                    f"{headers[index] or f'Column {index + 1}'}: {' '.join((cell or '').split())}"
                    for index, cell in enumerate(row[: len(headers)])
                    if cell and cell.strip()
                ]
                if fields:
                    rows.append(f"Table {table_number} row: " + "; ".join(fields) + ".")
        return "\n".join(rows)

    @staticmethod
    def extract(file_path: str | Path) -> ExtractedDocument:
        path = Path(file_path)
        warnings = []
        try:
            if path.suffix.lower() in {".txt", ".md"}:
                pages = [SourcePage(None, path.read_text(encoding="utf-8-sig"))]
            elif path.suffix.lower() in {".csv", ".tsv"}:
                pages = [SourcePage(None, LoaderService._delimited_text(path))]
            elif path.suffix.lower() == ".pdf":
                reader = PdfReader(path)
                if reader.is_encrypted:
                    raise InvalidDocument("Encrypted PDFs are not supported")
                pages = []
                size = 0
                with pdfplumber.open(path) as structured:
                    tables = [LoaderService._table_text(page) for page in structured.pages]
                descriptions = [""] * len(reader.pages)
                if settings.VISUAL_EXTRACTION_ENABLED:
                    from services.visual_extraction import describe_pdf_pages

                    descriptions = describe_pdf_pages(path)
                    if len(descriptions) != len(reader.pages):
                        raise InvalidDocument("Visual extraction returned an invalid page count")
                    warnings.append(
                        "Visual descriptions are machine-generated and may be inaccurate. Verify charts and images in the original document."
                    )
                for number, page in enumerate(reader.pages, 1):
                    part = page.extract_text() or ""
                    if tables[number - 1]:
                        part += "\n\n" + tables[number - 1]
                    if descriptions[number - 1]:
                        part += "\n\n" + LoaderService._visual_text(descriptions[number - 1])
                    size += len(part) + 2
                    if size > settings.MAX_TEXT_CHARACTERS:
                        raise UploadTooLarge("Extracted document exceeds the text limit")
                    if not part.strip():
                        if len(getattr(page, "images", [])):
                            raise InvalidDocument(
                                f"Page {number} contains an image but no extractable text; run OCR before uploading"
                            )
                        warnings.append(
                            f"Page {number} has no extractable text; check for blank pages or missing graphical content."
                        )
                    pages.append(SourcePage(number, normalize_pdf_text(part)))
                warnings.append(
                    "PDF extraction preserves text, not visual layout. Verify tables, columns and image content against the source."
                )
            else:
                raise InvalidDocument("Only PDF, TXT, Markdown, CSV and TSV files are supported")
        except (InvalidDocument, UploadTooLarge):
            raise
        except Exception as exc:
            raise InvalidDocument(
                "The document could not be read; check its format and UTF-8 encoding"
            ) from exc
        result = ExtractedDocument(pages, warnings)
        if len(result.text) > settings.MAX_TEXT_CHARACTERS:
            raise UploadTooLarge("Extracted document exceeds the text limit")
        if not result.text.strip():
            raise InvalidDocument(
                "Document contains no extractable text; scanned PDFs need OCR first"
            )
        return result

    @staticmethod
    def extract_text(file_path: str | Path) -> str:
        return LoaderService.extract(file_path).text
