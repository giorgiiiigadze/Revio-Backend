from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator


def validate_pdf(value):
    if value.size > settings.SOURCE_MAX_UPLOAD_BYTES:
        raise ValidationError("PDF exceeds the configured upload size limit.")
    if Path(value.name).suffix.lower() != ".pdf":
        raise ValidationError("Upload a PDF file.")
    position = value.tell()
    try:
        value.seek(0)
        header = value.read(8)
        value.seek(max(0, value.size - 1024))
        trailer = value.read()
    finally:
        value.seek(position)
    if not header.startswith(b"%PDF-") or b"%%EOF" not in trailer:
        raise ValidationError("Invalid PDF file.")


def validate_source(source_type, raw_text, file, url):
    if source_type in ("text", "prompt"):
        if len(raw_text) > settings.AI_MAX_SOURCE_LENGTH:
            raise ValidationError({"raw_text": "Text exceeds the supported AI source length."})
        if not raw_text.strip():
            raise ValidationError({"raw_text": "Text is required for this source type."})
        if file or url:
            raise ValidationError("Text and prompt sources accept only raw_text.")
    elif source_type == "pdf":
        if not file:
            raise ValidationError({"file": "A PDF upload is required."})
        if raw_text or url:
            raise ValidationError("PDF sources accept only a file.")
        validate_pdf(file)
    elif source_type in ("website", "youtube"):
        if not url:
            raise ValidationError({"url": "A URL is required."})
        URLValidator(schemes=["http", "https"])(url)
        if raw_text or file:
            raise ValidationError("URL sources accept only a URL.")
    else:
        raise ValidationError({"source_type": "Invalid source type."})
