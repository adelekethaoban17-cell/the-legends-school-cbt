"""Validation for optional question images. Does not require extra packages."""

from pathlib import Path

from django.core.exceptions import ValidationError

MAX_QUESTION_IMAGE_BYTES = 2 * 1024 * 1024
ALLOWED_EXTENSIONS = {".gif", ".jpeg", ".jpg", ".png", ".webp"}
_SIGNATURES = (
    (b"\x89PNG\r\n\x1a\n", ".png"),
    (b"\xff\xd8\xff", ".jpg"),
    (b"GIF87a", ".gif"),
    (b"GIF89a", ".gif"),
    (b"RIFF", ".webp"),
)


def validate_question_image(uploaded_file):
    """Reject files that are too large or are not a permitted still image."""
    if not uploaded_file:
        return

    size = getattr(uploaded_file, "size", None)
    if size is None:
        raise ValidationError("The image file could not be read.")
    if size > MAX_QUESTION_IMAGE_BYTES:
        raise ValidationError("Question images must be 2 MB or smaller.")

    name = getattr(uploaded_file, "name", "") or ""
    extension = Path(name).suffix.lower()
    if extension == ".jpeg":
        extension = ".jpg"
    if extension not in ALLOWED_EXTENSIONS:
        raise ValidationError("Use a JPEG, PNG, GIF, or WebP image.")

    header = uploaded_file.read(16)
    if hasattr(uploaded_file, "seek"):
        uploaded_file.seek(0)
    kind = _image_kind(header)
    if kind is None:
        raise ValidationError("The file is not a recognized JPEG, PNG, GIF, or WebP image.")
    if kind == ".jpg" and extension not in {".jpg", ".jpeg"}:
        raise ValidationError("The file contents do not match the image file name.")
    if kind != ".jpg" and kind != extension:
        raise ValidationError("The file contents do not match the image file name.")


def _image_kind(header):
    if header.startswith(b"RIFF") and header[8:12] == b"WEBP":
        return ".webp"
    for signature, kind in _SIGNATURES:
        if kind == ".webp":
            continue
        if header.startswith(signature):
            return kind
    return None
