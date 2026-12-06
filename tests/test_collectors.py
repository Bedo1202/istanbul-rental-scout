
import json

import pytest

from collectors.csv_collector import CSVCollector
from collectors.json_collector import JSONCollector


# 1. JSON collector

def test_json_collector_reads_list_of_records(tmp_path):

    path = tmp_path / "listings.json"
    path.write_text(
        json.dumps([{"ilan_no": "A1"}, {"ilan_no": "A2"}]),
        encoding="utf-8"
    )

    records = JSONCollector(path).collect()

    assert [record["ilan_no"] for record in records] == ["A1", "A2"]


def test_json_collector_missing_file_raises(tmp_path):

    with pytest.raises(FileNotFoundError):
        JSONCollector(tmp_path / "missing.json").collect()


def test_json_collector_rejects_non_list(tmp_path):

    path = tmp_path / "listings.json"
    path.write_text(json.dumps({"ilan_no": "A1"}), encoding="utf-8")

    with pytest.raises(ValueError):
        JSONCollector(path).collect()


def test_json_collector_rejects_non_dict_element(tmp_path):

    path = tmp_path / "listings.json"
    path.write_text(json.dumps([{"ilan_no": "A1"}, 42]), encoding="utf-8")

    with pytest.raises(ValueError):
        JSONCollector(path).collect()


def test_json_collector_malformed_json_raises_value_error(tmp_path):

    path = tmp_path / "listings.json"
    path.write_text("[{broken", encoding="utf-8")

    # json.JSONDecodeError is a subclass of ValueError
    with pytest.raises(ValueError):
        JSONCollector(path).collect()


# 2. CSV collector

def test_csv_collector_handles_bom_and_blank_lines(tmp_path):

    path = tmp_path / "listings.csv"
    path.write_text(
        "\n"
        "ilan_no,fiyat\n"
        "\n"
        "B1,25000\n"
        "B2,26000\n",
        encoding="utf-8-sig"
    )

    records = CSVCollector(path).collect()

    assert [record["ilan_no"] for record in records] == ["B1", "B2"]
    assert records[0]["fiyat"] == "25000"


def test_csv_collector_missing_file_raises(tmp_path):

    with pytest.raises(FileNotFoundError):
        CSVCollector(tmp_path / "missing.csv").collect()


def test_csv_collector_headers_only_raises(tmp_path):

    path = tmp_path / "listings.csv"
    path.write_text("ilan_no,fiyat\n", encoding="utf-8")

    with pytest.raises(ValueError):
        CSVCollector(path).collect()


def test_csv_collector_empty_file_raises(tmp_path):

    path = tmp_path / "listings.csv"
    path.write_text("", encoding="utf-8")

    with pytest.raises(ValueError):
        CSVCollector(path).collect()
