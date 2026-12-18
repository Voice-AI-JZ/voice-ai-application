from __future__ import annotations

from datetime import UTC, date, datetime, time

import pytest

from app.models.identity import Business
from app.services.booking import local_to_utc
from app.validation import normalize_phone, validate_german_e164, validate_phone

BERLIN = Business(name="x", timezone="Europe/Berlin")


@pytest.mark.parametrize(
    ("day", "expected_utc_hour"),
    [
        (date(2026, 3, 28), 9),  # CET (UTC+1), day before DST starts
        (date(2026, 3, 29), 8),  # CEST (UTC+2), DST started at 02:00 that night
        (date(2026, 10, 24), 8),  # CEST
        (date(2026, 10, 25), 9),  # CET again after DST ended
    ],
)
def test_local_to_utc_handles_dst(day: date, expected_utc_hour: int) -> None:
    converted = local_to_utc(BERLIN, day, time(10, 0))
    assert converted.tzinfo == UTC
    assert converted == datetime(day.year, day.month, day.day, expected_utc_hour, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("+49 30 23125 100", "+493023125100"), ("+49-30-1234567", "+49301234567"), ("+49 (30) 123/4567", "+49301234567")],
)
def test_german_e164_normalisation(raw: str, expected: str) -> None:
    assert normalize_phone(raw) == expected
    assert validate_german_e164(raw) == expected


@pytest.mark.parametrize("raw", ["030 1234567", "+44 20 7946 0958", "+49 12", "+49abc1234567", ""])
def test_german_e164_rejects(raw: str) -> None:
    with pytest.raises(ValueError):
        validate_german_e164(raw)


@pytest.mark.parametrize(
    ("raw", "expected"), [("+91 98765 43210", "+919876543210"), ("0049 151 2345678", "+491512345678")]
)
def test_generic_phone(raw: str, expected: str) -> None:
    assert validate_phone(raw) == expected


@pytest.mark.parametrize("raw", ["12345", "+12", "phone", "+1234567890123456"])
def test_generic_phone_rejects(raw: str) -> None:
    with pytest.raises(ValueError):
        validate_phone(raw)
