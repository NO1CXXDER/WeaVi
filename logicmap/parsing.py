"""Parse supported uploads without changing the text used for source offsets."""

import re

import pymupdf


class InvalidUpload(ValueError):
    """The supplied bytes cannot be accepted as the requested file type."""


class ParseFailure(ValueError):
    """The PDF was accepted but its pages could not be converted to text."""


# Compressed PDF streams can expand well beyond the upload byte limit.
MAX_PDF_TEXT_CHARS = 10_000_000
BINARY_CONTROLS = re.compile(r"[\x00-\x08\x0b\x0e-\x1f\x7f-\x9f]")


def pdf_pages(document: pymupdf.Document) -> list[str]:
    if not document.is_pdf:
        raise InvalidUpload("Expected a PDF document.")
    if document.needs_pass:
        raise ParseFailure("PDF requires a password.")

    pages = []
    characters = 0
    for page in document:
        text = page.get_text()
        characters += len(text)
        if characters > MAX_PDF_TEXT_CHARS:
            raise ParseFailure("PDF exceeds the extracted text limit.")
        pages.append(text)

    if not any(text.strip() for text in pages):
        raise ParseFailure("PDF has no selectable text.")
    return pages


def parse_upload(kind: str, content: bytes) -> list[str]:
    if not content:
        raise InvalidUpload("The uploaded file is empty.")
    if kind == "pdf":
        if not content.startswith(b"%PDF-"):
            raise InvalidUpload("Invalid PDF file signature.")
        try:
            with pymupdf.open(stream=content, filetype="pdf") as document:
                return pdf_pages(document)
        except (ParseFailure, InvalidUpload):
            raise
        except (ValueError, RuntimeError, pymupdf.mupdf.FzErrorBase) as error:
            raise ParseFailure("Cannot read damaged PDF.") from error

    if kind not in {"txt", "md"}:
        raise InvalidUpload("Supported file types are PDF, Markdown and plain text.")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise InvalidUpload("Text files must be UTF-8.") from error
    if not text.strip() or BINARY_CONTROLS.search(text) or text.startswith("%PDF-"):
        raise InvalidUpload("Expected a nonempty text file.")
    return [text]
