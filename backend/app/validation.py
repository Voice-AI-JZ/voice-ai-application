"""Reusable validators shared by request schemas."""

from __future__ import annotations

import re

from app.config import SUPPORTED_LANGUAGES

_GENERIC_PHONE = re.compile(r"^\+\d{6,15}$")


def normalize_phone(value: str) -> str:
    """Strip spaces, dashes, dots, slashes and brackets; keep the leading +."""
    return re.sub(r"[\s\-./()]", "", value or "")


def validate_phone(value: str) -> str:
    normalized = normalize_phone(value)
    if normalized.startswith("00"):
        normalized = "+" + normalized[2:]
    if not _GENERIC_PHONE.match(normalized):
        raise ValueError("Enter a phone number in international format, e.g. +49 151 2345678")
    return normalized


def validate_languages(values: list[str], *, allow_empty: bool = False) -> list[str]:
    cleaned: list[str] = []
    for v in values:
        code = (v or "").strip().lower()
        if code not in SUPPORTED_LANGUAGES:
            raise ValueError(f"Unsupported language '{v}'. Supported: {', '.join(SUPPORTED_LANGUAGES)}")
        if code not in cleaned:
            cleaned.append(code)
    if not cleaned and not allow_empty:
        raise ValueError("Select at least one language")
    return cleaned


def validate_password_strength(value: str) -> str:
    if len(value) < 8 or not re.search(r"[A-Za-z]", value) or not re.search(r"\d", value):
        raise ValueError("Password must be at least 8 characters and contain a letter and a digit")
    if len(value) > 128:
        raise ValueError("Password must be at most 128 characters")
    return value
