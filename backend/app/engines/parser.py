"""解析引擎（docs/05 §2）：编码/分隔符/表头嗅探 → DataFrame → 预览 JSON。

分层纪律：engines 只依赖数据处理库，禁止 import fastapi/celery/sqlalchemy。
"""

import csv
import io
import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, time
from typing import Any

import numpy as np
import pandas as pd
from charset_normalizer import from_bytes

_CANDIDATE_ENCODINGS = ("gb18030", "big5", "latin-1")
_DELIMITERS = ",;\t|"
_PREVIEW_ROWS = 100


@dataclass
class ParseResult:
    df: pd.DataFrame
    encoding: str | None  # excel 为 None
    delimiter: str | None  # excel 为 None
    raw_columns: list[str] | None = None  # 原始表头（RV003 重复列名判定；pandas 会改写重名）
    warnings: list[str] = field(default_factory=list)


def detect_encoding(data: bytes) -> str:
    """UTF-8 严格优先（避免 cp949 等小样本误判），非 UTF-8 走限定候选的嗅探。

    平台面向中文临床数据：候选限定 gb18030（gbk/gb2312 超集）/big5/latin-1，
    防止 charset-normalizer 将短 GBK 样本误判为韩文 cp949。
    """
    if data.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    try:
        data.decode("utf-8")
        return "utf-8"
    except UnicodeDecodeError:
        pass
    best = from_bytes(data, cp_isolation=list(_CANDIDATE_ENCODINGS)).best()
    if best is not None and best.encoding:
        enc = best.encoding.lower().replace("_", "-")
        if enc in {"gb2312", "gbk"}:
            return "gb18030"
        return enc
    return "gb18030"  # 中文数据兜底（gbk/gb2312 超集）


def detect_delimiter(sample: str) -> str:
    try:
        return csv.Sniffer().sniff(sample, delimiters=_DELIMITERS).delimiter
    except csv.Error:
        # 单列文件（无分隔符）Sniffer 会失败
        return ","


def has_header(sample: str, delimiter: str) -> bool:
    try:
        return csv.Sniffer().has_header(sample)
    except csv.Error:
        return True


def _raw_header(text: str, delimiter: str) -> list[str] | None:
    """第一行按 csv 语义切分（含引号处理），供 RV003 重复列名判定。"""
    first_line = text.split("\n", 1)[0]
    try:
        return next(csv.reader([first_line], delimiter=delimiter))
    except StopIteration:
        return None


def parse_csv(data: bytes) -> ParseResult:
    encoding = detect_encoding(data)
    text = data.decode(encoding, errors="replace")
    sample = text[:8192]
    delimiter = detect_delimiter(sample)
    header = 0 if has_header(sample, delimiter) else None
    df = pd.read_csv(io.StringIO(text), sep=delimiter, header=header)
    raw_columns = _raw_header(text, delimiter) if header == 0 else None
    return ParseResult(df=df, encoding=encoding, delimiter=delimiter, raw_columns=raw_columns)


def _has_group_title_row(raw: pd.DataFrame) -> bool:
    """检测「首行为分组标题、第二行为真实列名」的两级表头布局。

    真实世界临床 Excel 常见：第 1 行是合并单元格的分组名（基础疾病/术中资料…），
    大量列为空；第 2 行才是真正的列名。判定规则：
    - 首行非空单元格数 < 总列数的一半（分组标题只覆盖少数列），且
    - 第 2 行非空单元格数 >= 总列数的 80%（真实列名几乎填满），且
    - 首行与第 2 行的文本重叠比例低（排除首行就是列名的正常情况）。
    """
    if len(raw) < 2:
        return False
    n_cols = raw.shape[1]
    row1 = [str(v).strip() for v in raw.iloc[0].tolist() if pd.notna(v) and str(v).strip()]
    row2 = [str(v).strip() for v in raw.iloc[1].tolist() if pd.notna(v) and str(v).strip()]
    if not row1 or not row2:
        return False
    if len(row1) >= n_cols * 0.5:
        return False
    if len(row2) < n_cols * 0.8:
        return False
    overlap = len(set(row1) & set(row2))
    return overlap < len(row1) * 0.5


def parse_excel(data: bytes) -> ParseResult:
    """解析 Excel；自动识别两级表头（首行分组标题 → 第 2 行列名）。"""
    raw = pd.read_excel(io.BytesIO(data), header=None)
    header_row_idx = 0
    if _has_group_title_row(raw):
        header_row_idx = 1
    header = raw.iloc[header_row_idx].tolist()
    df = raw.iloc[header_row_idx + 1 :].copy()
    # 先丢弃表头为空的尾列（Excel 常见的空白占位列），再命名：否则多个空表头
    # 都变成字符串 "nan" 触发 RV003 重复列名 blocker。
    keep = [i for i, h in enumerate(header) if pd.notna(h) and str(h).strip()]
    df = df.iloc[:, keep]
    header = [header[i] for i in keep]
    df.columns = [str(c).replace("\n", "").strip() for c in header]
    df = df.reset_index(drop=True)
    # header=None 读入时表头行是字符串、数据行是数字，pandas 对混合列统一给 object；
    # 切掉表头后若不重新推断，所有数值列都停留在 object —— infer_dtype 的
    # is_numeric_dtype 分支永远走不到，整数分类列（如 7 级温度编码）会被判为连续
    # 变量，进而被 IQR 异常值规则误报并被自动截尾成小数（真实数据 2027-01-02 抓到）。
    # 只在一列能"全部"解析为数值时才转换，含非数值内容的列（"12" 与 "未知"混排）
    # 保留 object 以免 coerce 改数据。
    for col in df.columns:
        s = df[col]
        if s.dtype != object or s.map(lambda v: isinstance(v, str)).any():
            continue
        # object 但元素全是数字（int/float，可能夹 NaN）：用 pd.to_numeric 安全恢复 dtype
        numeric = pd.to_numeric(s, errors="coerce")
        if numeric.notna().sum() == s.notna().sum():
            df[col] = numeric
            continue
        # 元素全是日期（Excel 日期列读入后是 datetime.datetime 的 object 列）：恢复 datetime64
        import datetime as _dt

        non_null = s.dropna()
        if (
            len(non_null)
            and non_null.map(lambda v: isinstance(v, (pd.Timestamp, _dt.datetime))).all()
        ):
            df[col] = pd.to_datetime(s, errors="raise")
    # 列名仅去除换行（Excel 表头常用 Alt+Enter 换行排版），其余保持原样
    raw_columns = [str(c) for c in header]
    return ParseResult(df=df, encoding=None, delimiter=None, raw_columns=raw_columns)


def parse(data: bytes, source_type: str) -> ParseResult:
    if source_type == "excel":
        return parse_excel(data)
    return parse_csv(data)


def normalize_json_value(value: Any) -> Any:
    """Recursively convert pandas/numpy values to JSON-compatible primitives."""
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return None if not math.isfinite(value) else value
    try:
        if bool(pd.isna(value)):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(value, (pd.Timestamp, pd.Timedelta)):
        return value.isoformat()
    if isinstance(value, np.ndarray):
        return normalize_json_value(value.tolist())
    if isinstance(value, np.generic):
        return normalize_json_value(value.item())
    if isinstance(value, Mapping):
        normalized = {}
        for key, item in value.items():
            normalized_key = normalize_json_value(key)
            if (
                not isinstance(normalized_key, (str, bool, int, float))
                and normalized_key is not None
            ):
                normalized_key = str(normalized_key)
            normalized[normalized_key] = normalize_json_value(item)
        return normalized
    if isinstance(value, (list, tuple, set)):
        return [normalize_json_value(item) for item in value]
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    return str(value)


def preview_json(df: pd.DataFrame, n: int = _PREVIEW_ROWS) -> dict[str, Any]:
    """前 n 行预览：NaN/NaT → None，numpy 标量 → 原生类型（JSON 可序列化）。"""
    head = df.head(n)
    rows = [
        [normalize_json_value(v) for v in row] for row in head.itertuples(index=False, name=None)
    ]
    return {
        "columns": [str(c) for c in head.columns],
        "rows": rows,
        "total_rows": len(df),
    }
