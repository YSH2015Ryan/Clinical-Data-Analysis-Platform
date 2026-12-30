"""T-FIX 回归：Excel 两级表头（首行分组标题 → 第 2 行真实列名）。

真实临床采集表常见布局：第 1 行是合并单元格的分组名（基础疾病/术中资料…），
第 2 行才是列名。此前 pd.read_excel 默认把第 1 行当表头，导致全部列变成
Unnamed/分组名、真实表头被当成第一条数据、所有数值列报 RV301 blocker。
"""

import io

import pandas as pd
from app.engines.parser import _has_group_title_row, parse_excel

N_COLS = 30


def _two_level_xlsx() -> bytes:
    """模拟真实采集表：首行仅 6 个分组标题，第 2 行 28 个列名，尾列 2 列全空。"""
    group = [None] * N_COLS
    for idx, name in (
        (0, "序号"),
        (10, "基础疾病"),
        (17, "术前评估"),
        (21, "术中资料"),
        (25, "术后康复"),
        (28, "术后并发症"),
    ):
        group[idx] = name
    header = [f"col{i}" for i in range(28)] + [None, None]
    rows = [group, header]
    for i in range(1, 6):
        data_row = [None] * N_COLS
        data_row[0] = i
        data_row[1] = f"2026-01-0{i}"
        data_row[2] = 60 + i
        for j in range(3, 28):
            data_row[j] = 0
        rows.append(data_row)
    buf = io.BytesIO()
    pd.DataFrame(rows).to_excel(buf, index=False, header=False)
    return buf.getvalue()


def _flat_xlsx() -> bytes:
    buf = io.BytesIO()
    pd.DataFrame({"a": [1, 2], "b": ["x", "y"]}).to_excel(buf, index=False)
    return buf.getvalue()


class TestGroupTitleDetection:
    def test_detects_two_level_header(self) -> None:
        raw = pd.read_excel(io.BytesIO(_two_level_xlsx()), header=None)
        assert _has_group_title_row(raw) is True

    def test_flat_header_not_flagged(self) -> None:
        raw = pd.read_excel(io.BytesIO(_flat_xlsx()), header=None)
        assert _has_group_title_row(raw) is False

    def test_single_row_sheet_not_flagged(self) -> None:
        raw = pd.DataFrame([[1, 2, 3]])
        assert _has_group_title_row(raw) is False


class TestParseExcelTwoLevel:
    def test_header_row_is_second_row(self) -> None:
        res = parse_excel(_two_level_xlsx())
        assert list(res.df.columns)[:3] == ["col0", "col1", "col2"]
        assert res.df.shape == (5, 28)  # 5 数据行；2 个全空尾列被丢弃

    def test_first_data_row_is_not_header_text(self) -> None:
        res = parse_excel(_two_level_xlsx())
        assert res.df.iloc[0]["col0"] == 1

    def test_flat_workbook_unchanged(self) -> None:
        res = parse_excel(_flat_xlsx())
        assert list(res.df.columns) == ["a", "b"]
        assert len(res.df) == 2

    def test_newline_in_header_removed(self) -> None:
        buf = io.BytesIO()
        pd.DataFrame([["BMI\n(kg/m²)", "年龄\n(岁)"], [23.9, 72]]).to_excel(
            buf, index=False, header=False
        )
        res = parse_excel(buf.getvalue())
        assert list(res.df.columns) == ["BMI(kg/m²)", "年龄(岁)"]

    def test_empty_header_tail_columns_dropped_not_named_nan(self) -> None:
        """回归：空表头尾列曾被 str(None) 命名为 "nan"，两列同名触发 RV003 blocker。"""
        res = parse_excel(_two_level_xlsx())
        assert "nan" not in list(res.df.columns)
        assert not any(str(c) == "nan" for c in res.raw_columns or [])
