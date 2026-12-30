"""T-FIX 回归：_put_df 对混合类型 object 列（datetime + 字符串）的 Parquet 序列化。

真实 Excel 日期列常混有无法解析的字符串（RV302 警告），此前 pyarrow 抛
ArrowTypeError 导致 preprocess 阶段整个 run FAILED。
"""

import io

import pandas as pd
import pytest
from app.workers.analysis_tasks import _put_df, _to_parquet_scalar


class _MemStorage:
    def __init__(self) -> None:
        self.blobs: dict[str, bytes] = {}

    def put(self, key: str, data, length: int = -1, content_type: str = "") -> str:
        self.blobs[key] = data.read()
        return key


def test_mixed_date_and_string_column_serializes() -> None:
    df = pd.DataFrame(
        {
            "出院日期": ["2026-02-28", pd.Timestamp("2026-03-01"), "2026/13/45", None],
            "value": [1.0, 2.0, 3.0, 4.0],
        }
    )
    storage = _MemStorage()
    key = _put_df(storage, "runs/x.parquet", df)
    back = pd.read_parquet(io.BytesIO(storage.blobs[key]))
    assert len(back) == 4
    assert back["出院日期"].iloc[1] == "2026-03-01T00:00:00"  # Timestamp → ISO
    assert back["出院日期"].iloc[2] == "2026/13/45"  # 原样保留，不丢信息
    assert pd.isna(back["出院日期"].iloc[3])


def test_nat_and_na_become_null() -> None:
    assert _to_parquet_scalar(pd.NaT) is None
    assert _to_parquet_scalar(pd.NA) is None
    assert _to_parquet_scalar(None) is None
    assert _to_parquet_scalar(float("nan")) is None


def test_datetime_becomes_iso() -> None:
    assert _to_parquet_scalar(pd.Timestamp("2026-01-02 03:04:05")) == "2026-01-02T03:04:05"


def test_numeric_columns_untouched() -> None:
    df = pd.DataFrame({"a": [1, 2], "b": [0.5, 1.5]})
    storage = _MemStorage()
    _put_df(storage, "k", df)
    back = pd.read_parquet(io.BytesIO(storage.blobs["k"]))
    assert back["a"].dtype.kind == "i"
    assert back["b"].dtype.kind == "f"


@pytest.mark.parametrize(
    "value, expected",
    [(True, "True"), ("x", "x"), (3, "3")],
)
def test_other_scalars_stringified(value: object, expected: str) -> None:
    assert _to_parquet_scalar(value) == expected
