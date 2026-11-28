"""Readable report tables: chosen columns, formatted values, device rows."""
from types import SimpleNamespace

from core import report_columns as rc
from core.smartswitch import _note_text


def _res(file_path, module="x"):
    return SimpleNamespace(file_path=file_path, module=module)


def test_runestone_table_shows_readable_columns():
    rows = [{"_id": 1, "package_name": "com.viber.voip", "class_name": "HomeActivity",
             "start_time": 1758309071000, "start_time_string": "2026/09/19 21:11:11",
             "end_time": 1758309079000, "end_time_string": "2026/09/19 21:11:19",
             "timezone_id": "Europe/Prague", "created_at": 1758309100000}]
    r = _res(r"C:\out\samsung_app_usage.json")
    fields = [f for f, _l, _w in rc.columns(r, rows)]
    assert fields == ["start_time_string", "end_time_string", "package_name", "class_name"]
    assert rc.spec_of(r)[0] == "activity"
    assert rc.cell(rows[0], "start_time_string") == "2026-09-19 21:11:11"


def test_generic_table_skips_technical_fields_and_limits_columns():
    rows = [{"_id": 1, "created_at": 5, "time": 1758309071000, "time_string": "x",
             **{f"f{i}": "v" for i in range(10)}}]
    fields = [f for f, _l, _w in rc.columns(_res(r"C:\out\samsung_new_table.json"), rows)]
    assert "_id" not in fields and "created_at" not in fields and "time" not in fields
    assert len(fields) == rc.MAX_COLS


def test_empty_columns_left_out():
    rows = [{"name": "Jan", "phone": ["+420123"], "email": []}]
    fields = [f for f, _l, _w in rc.columns(_res("contacts.json"), rows)]
    assert fields == ["name|display_name", "phone|number"]


def test_value_formatting():
    assert rc.fmt("phone", ["+420 1", "+420 2"]) == "+420 1, +420 2"
    assert rc.fmt("email", []) == ""
    assert rc.fmt("size", 1536) == "1.5 KB"
    assert rc.fmt("title", str(b"\x01\x00")) == ""          # binary repr is not shown
    assert rc.fmt("read", True) == rc.fmt("read", "True")
    assert rc.fmt("body", "a\n  b") == "a b"
    assert len(rc.fmt("body", "x" * 2000)) == 600


def test_device_rows_skip_missing_values():
    rows = dict(rc.device_rows({"model": "SM-A536B", "serial": "N/A", "imei": ""}))
    assert list(rows.values()) == ["SM-A536B"]


def test_note_text():
    assert _note_text(b"\x01\x00\x00\x00") == ""
    assert _note_text("  Nákup ") == "Nákup"
    assert _note_text("Nákup".encode()) == "Nákup"


def test_groups_in_report_order():
    rs = [_res("samsung_charging_log.json"), _res("sms.json"), _res("backup_inventory.json"),
          _res("wifi.json")]
    labels = [g for g, _m in rc.grouped(rs)]
    assert len(labels) == 4
    assert [m[0].file_path for _g, m in rc.grouped(rs)] == [
        "sms.json", "wifi.json", "samsung_charging_log.json", "backup_inventory.json"]
