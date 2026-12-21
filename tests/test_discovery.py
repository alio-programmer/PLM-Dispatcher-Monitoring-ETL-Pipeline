from __future__ import annotations

from datetime import date

from etl.extract import discover_dispatcher_files


def test_dated_partition_takes_precedence_over_flat_demo_files(tmp_path):
    (tmp_path / "flat.jsonl").write_text("", encoding="utf-8")
    partition = tmp_path / "20260102"
    partition.mkdir()
    expected = partition / "dispatcher-a.jsonl"
    expected.write_text("", encoding="utf-8")

    assert discover_dispatcher_files(tmp_path, date(2026, 1, 2)) == [str(expected)]
    assert discover_dispatcher_files(tmp_path, date(2026, 1, 3)) == [
        str(tmp_path / "flat.jsonl")
    ]
