"""Every date format in a LinkedIn data export parses (unparsed dates were silently dropped)."""

from datetime import datetime

import pytest

from src.ingestion.linkedin_dump import parse_linkedin_date


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("2026-11-04 22:54:01 UTC", datetime(2026, 11, 4, 22, 54, 1)),  # messages.csv
        ("2020/05/01 21:42:43 UTC", datetime(2020, 5, 1, 21, 42, 43)),  # Endorsement_*_Info.csv
        ("06/20/18, 06:14 PM", datetime(2018, 6, 20, 18, 14)),  # Recommendations_Received.csv
        ("04 Nov 2026", datetime(2026, 11, 4)),  # Connections.csv
        ("2026-10-29 20:37:31", datetime(2026, 10, 29, 20, 37, 31)),  # Reactions/Comments/Shares
    ],
)
def test_export_date_formats(raw, expected):
    assert parse_linkedin_date(raw) == expected


def test_blank_and_garbage_dates_are_none():
    assert parse_linkedin_date("") is None
    assert parse_linkedin_date("not a date") is None
