"""T-FIX 回归：_jsonable 必须处理原生 datetime/date（Excel 日期列统计量）。"""

import datetime

import pandas as pd
from app.engines.pipeline import _jsonable


def test_native_datetime_to_iso() -> None:
    assert _jsonable(datetime.datetime(2026, 2, 28, 13, 30)) == "2026-02-28T13:30:00"


def test_native_date_to_iso() -> None:
    assert _jsonable(datetime.date(2026, 2, 28)) == "2026-02-28"


def test_nat_and_na_to_none() -> None:
    assert _jsonable(pd.NaT) is None
    assert _jsonable(pd.NA) is None


def test_nested_dict_with_dates() -> None:
    out = _jsonable({"min": datetime.date(2026, 1, 1), "vals": [datetime.datetime(2026, 1, 2)]})
    assert out == {"min": "2026-01-01", "vals": ["2026-01-02T00:00:00"]}


def test_json_dumps_succeeds() -> None:
    import json

    payload = {"steps": [{"statistics": {"last_date": datetime.date(2026, 3, 1), "n": 3}}]}
    out = json.loads(json.dumps(_jsonable(payload)))
    assert out["steps"][0]["statistics"]["last_date"] == "2026-03-01"
