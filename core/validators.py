"""
Centralized strict input validation for G-10 Self Help Group:
- Kenyan National ID (6–10 digits) and Passport (6–15 uppercase alphanumeric) validation
- Safe document upload validation (extension allowlist, 10 MB max size, magic-byte inspection)
- Safe image upload validation (JPEG/PNG/WEBP only, 5 MB max size, blocking SVG/HTML/executables)
- Anti-script-injection validator for plain-text inputs
"""

import os
import re

from django.core.exceptions import ValidationError

_KENYA_NATIONAL_ID_RE = re.compile(r"^\d{6,10}$")
_PASSPORT_RE = re.compile(r"^[A-Z0-9]{6,15}$")
_DANGEROUS_TEXT_RE = re.compile(
    r"(<\s*script\b|javascript\s*:|on(?:error|load|click)\s*=|\x00)",
    re.IGNORECASE,
)

ALLOWED_DOCUMENT_EXTENSIONS = frozenset(
    {".pdf", ".jpg", ".jpeg", ".png", ".webp", ".doc", ".docx", ".xls", ".xlsx", ".csv"}
)
ALLOWED_IMAGE_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".webp"})

MAX_DOCUMENT_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB
MAX_IMAGE_UPLOAD_BYTES = 5 * 1024 * 1024  # 5 MB


def validate_national_id_number(value: str) -> None:
    """Validate Kenyan National ID (6–10 digits) or Passport number (6–15 uppercase alphanumeric)."""
    cleaned = (value or "").strip().upper()
    if not cleaned:
        return
    if not (_KENYA_NATIONAL_ID_RE.match(cleaned) or _PASSPORT_RE.match(cleaned)):
        raise ValidationError(
            "Enter a valid Kenyan National ID (6–10 digits) or Passport number (6–15 letters/digits, no spaces or symbols)."
        )


def validate_no_script_injection(value: str) -> None:
    """Reject script tags, javascript: URLs, inline event handlers, and null bytes."""
    if not value:
        return
    if _DANGEROUS_TEXT_RE.search(str(value)):
        raise ValidationError("Input contains prohibited script or control characters.")


def _inspect_magic_bytes(uploaded_file, ext: str) -> None:
    """Verify file header magic bytes match declared PDF/PNG/JPEG extension (blocks spoofed uploads)."""
    if not hasattr(uploaded_file, "read"):
        return
    pos = uploaded_file.tell() if hasattr(uploaded_file, "tell") else None
    try:
        header = uploaded_file.read(16)
    finally:
        if pos is not None and hasattr(uploaded_file, "seek"):
            uploaded_file.seek(pos)

    if not header:
        raise ValidationError("Uploaded file is empty.")

    if ext == ".pdf" and not header.startswith(b"%PDF-"):
        raise ValidationError("Invalid PDF file: content header does not match a genuine PDF document.")
    if ext == ".png" and not header.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValidationError("Invalid PNG image: content header does not match a genuine PNG file.")
    if ext in {".jpg", ".jpeg"} and not header.startswith(b"\xff\xd8\xff"):
        raise ValidationError("Invalid JPEG image: content header does not match a genuine JPEG file.")


def validate_safe_document_upload(uploaded_file) -> None:
    """Validate document upload extension allowlist, max 10 MB size, and magic-byte integrity."""
    if not uploaded_file:
        return
    name = getattr(uploaded_file, "name", "") or ""
    ext = os.path.splitext(name)[1].lower()
    if ext not in ALLOWED_DOCUMENT_EXTENSIONS:
        raise ValidationError(
            f"Unsupported file type '{ext or 'unknown'}'. Allowed: PDF, JPG, PNG, WEBP, DOC/DOCX, XLS/XLSX, CSV."
        )
    size = getattr(uploaded_file, "size", None)
    if size is not None and size > MAX_DOCUMENT_UPLOAD_BYTES:
        raise ValidationError("Uploaded document exceeds the maximum permitted size of 10 MB.")
    _inspect_magic_bytes(uploaded_file, ext)


def validate_safe_image_upload(uploaded_file) -> None:
    """Validate image upload extension allowlist (blocks SVG/HTML), max 5 MB size, and magic bytes."""
    if not uploaded_file:
        return
    name = getattr(uploaded_file, "name", "") or ""
    ext = os.path.splitext(name)[1].lower()
    if ext not in ALLOWED_IMAGE_EXTENSIONS:
        raise ValidationError(
            f"Unsupported image type '{ext or 'unknown'}'. Allowed: JPG, JPEG, PNG, WEBP."
        )
    size = getattr(uploaded_file, "size", None)
    if size is not None and size > MAX_IMAGE_UPLOAD_BYTES:
        raise ValidationError("Uploaded image exceeds the maximum permitted size of 5 MB.")
    _inspect_magic_bytes(uploaded_file, ext)

