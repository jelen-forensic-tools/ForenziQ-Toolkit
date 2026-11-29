"""Parsing of `adb shell content query` output (core/extractor.py)."""
from core.extractor import parse_content_query


def test_values_with_commas_and_line_breaks():
    out = ("Row: 0 address=+420111, date=1700000000000, body=Meet me at 5, bring the file\n"
           "second line, still body=, type=1\n"
           "Row: 1 address=NULL, date=1700000001000, body=hi, type=2\n")
    rows = parse_content_query(out, ["address", "date", "body", "type"])
    assert rows == [
        {"address": "+420111", "date": "1700000000000",
         "body": "Meet me at 5, bring the file\nsecond line, still body=", "type": "1"},
        {"address": "", "date": "1700000001000", "body": "hi", "type": "2"},
    ]


def test_contact_name_with_comma():
    rows = parse_content_query("Row: 0 display_name=Doe, John, number=+420 1, type=2",
                               ["display_name", "number", "type"])
    assert rows == [{"display_name": "Doe, John", "number": "+420 1", "type": "2"}]


def test_unknown_columns():
    assert parse_content_query("Row: 0 _id=1, name=A, b, data=x") == [
        {"_id": "1", "name": "A, b", "data": "x"}]
    assert parse_content_query("") == []
    assert parse_content_query("No result found.") == []
