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
    tables: tuple[str, ...] = ()  # Markdown, one entry per table


@dataclass
class ExtractedDocument:
    pages: list[SourcePage]
    warnings: list[str] = field(default_factory=list)

    @property
    def text(self):
        return "\n\n".join(part for page in self.pages for part in (page.text, *page.tables) if part)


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
    def _markdown_table(rows):
        cells = [
            [" ".join((cell or "").split()).replace("|", "/") for cell in row] for row in rows
        ]
        header = [name or f"Column {i + 1}" for i, name in enumerate(cells[0])]
        lines = [header, ["---"] * len(header), *[row for row in cells[1:] if any(row)]]
        return "\n".join("| " + " | ".join(row) + " |" for row in lines)

    @staticmethod
    def _table_text(rows):
        """Render table rows with headers attached to each value for retrieval."""
        if hasattr(rows, "extract_tables"):
            tables = []
            for table in rows.extract_tables() or []:
                rendered = LoaderService._table_text(table)
                if rendered:
                    tables.append(rendered)
            return "\n".join(tables)
        if not rows or not rows[0]:
            return ""
        headers = [cell.strip() or f"Column {index + 1}" for index, cell in enumerate(rows[0])]
        lines = []
        for row in rows[1:]:
            fields = [
                f"{header}: {(row[index] if index < len(row) else '') or ''}".strip()
                for index, header in enumerate(headers)
                if index < len(row) and str(row[index] or "").strip()
            ]
            if fields:
                lines.append(f"Table 1 row: {'; '.join(fields)}.")
        return "\n".join(lines)

    @staticmethod
    def _page_tables(page):
        """Return (Markdown tables, page text without them or None if there are no tables)."""
        # Keep compatibility with older pdfplumber doubles and releases that only expose
        # extract_tables(). The richer find_tables() path removes table words from prose.
        if not hasattr(page, "find_tables"):
            tables = []
            for rows in page.extract_tables() or []:
                if len(rows) >= 2 and len(rows[0]) >= 2 and any(rows[0]):
                    tables.append(LoaderService._markdown_table(rows))
            return tuple(tables), None
        tables, boxes = [], []
        for table in page.find_tables():
            rows = table.extract()
            if len(rows) < 2 or len(rows[0]) < 2 or not any(rows[0]):
                continue  # Not a usable table: leave its words in the page text.
            tables.append(LoaderService._markdown_table(rows))
            boxes.append(table.bbox)
        if not tables:
            return (), None

        def outside(obj):
            if obj.get("object_type") != "char":
                return True
            x = (obj["x0"] + obj["x1"]) / 2
            y = (obj["top"] + obj["bottom"]) / 2
            return not any(x0 <= x <= x1 and top <= y <= bottom for x0, top, x1, bottom in boxes)

        return tuple(tables), page.filter(outside).extract_text() or ""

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
                    page_tables = [LoaderService._page_tables(page) for page in structured.pages]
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
                    tables, remaining = page_tables[number - 1]
                    part = (page.extract_text() or "") if remaining is None else remaining
                    if descriptions[number - 1]:
                        part += "\n\n" + LoaderService._visual_text(descriptions[number - 1])
                    size += len(part) + sum(map(len, tables)) + 2
                    if size > settings.MAX_TEXT_CHARACTERS:
                        raise UploadTooLarge("Extracted document exceeds the text limit")
                    if not part.strip() and not tables:
                        if len(getattr(page, "images", [])):
                            raise InvalidDocument(
                                f"Page {number} contains an image but no extractable text; run OCR before uploading"
                            )
                        warnings.append(
                            f"Page {number} has no extractable text; check for blank pages or missing graphical content."
                        )
                    pages.append(SourcePage(number, normalize_pdf_text(part), tables))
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
