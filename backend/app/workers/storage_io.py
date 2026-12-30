"""Worker 存储序列化工具（从 analysis_tasks 拆出，T-P2-2）。

- DataFrame ↔ Parquet（含混合类型列的兼容处理）
- 任意对象 → JSONB 兼容纯 Python 结构

纯函数，无 Celery/ORM 依赖；analysis_tasks.py 保留同名别名以维持既有 import 路径。
"""

import base64
import io
import json
import math
from typing import Any

import numpy as np
import pandas as pd


def to_parquet_scalar(v: Any) -> Any:
    """object 列统一为可序列化标量：datetime→ISO，null/NaT/NA→None，其余→str。"""
    if v is None or v is pd.NaT or v is pd.NA:
        return None
    try:
        if pd.isna(v):
            return None
    except (TypeError, ValueError):
        pass
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return str(v)


def put_df(storage: Any, key: str, df: pd.DataFrame) -> str:
    """DataFrame → Parquet → storage；返回 storage uri。

    Parquet 要求每列类型统一；真实数据常见混合列（如日期列同时含 datetime 与
    无法解析的字符串 "2026/13/45"），pyarrow 会抛 ArrowTypeError。把 object 列
    统一序列化为字符串（ISO 格式），保证可序列化且不丢信息。
    """
    buf = io.BytesIO()
    out = df.copy()
    for col in out.columns:
        if out[col].dtype == object:
            out[col] = out[col].map(to_parquet_scalar)
    out.to_parquet(buf, index=False)
    buf.seek(0)
    return str(storage.put(key, buf, buf.getbuffer().nbytes, "application/octet-stream"))


def get_df(storage: Any, key: str) -> pd.DataFrame:
    return pd.read_parquet(io.BytesIO(storage.get(key)))


def sanitize_for_jsonb(obj: Any) -> Any:
    """将任意对象转为 PostgreSQL JSONB 兼容的纯 Python 结构。

    策略：用带自定义 default 的 json.dumps 做一次序列化，再 loads 回来。
    这样可以覆盖 np.integer / np.floating / pd.NA / pd.Timestamp / tuple 等
    所有非标准类型，同时把 NaN/Inf 替换为 null（JSON 标准不支持它们）。
    """

    def _default(o: Any) -> Any:
        if isinstance(o, np.floating):
            v = float(o)
            return None if (math.isnan(v) or math.isinf(v)) else v
        if isinstance(o, np.integer):
            return int(o)
        if isinstance(o, np.ndarray):
            return o.tolist()
        if isinstance(o, np.bool_):
            return bool(o)
        if o is pd.NA or o is pd.NaT:
            return None
        if isinstance(o, pd.Timestamp):
            return o.isoformat()
        if isinstance(o, tuple | set | frozenset):
            return list(o)
        if isinstance(o, bytes):
            return base64.b64encode(o).decode()
        raise TypeError(f"Object of type {type(o).__name__} is not JSON serializable")

    def _fix_floats(o: Any) -> Any:
        if isinstance(o, float):
            return None if (math.isnan(o) or math.isinf(o)) else o
        if isinstance(o, dict):
            return {k: _fix_floats(v) for k, v in o.items()}
        if isinstance(o, list):
            return [_fix_floats(v) for v in o]
        return o

    try:
        # 先 fix 原生 float 的 NaN/Inf（json.dumps 遇到它们会直接报错而不走 default）
        cleaned = _fix_floats(obj)
        return json.loads(json.dumps(cleaned, default=_default))
    except Exception:
        # 兜底：对象无法序列化时返回 None，不让整个任务崩溃
        return None
