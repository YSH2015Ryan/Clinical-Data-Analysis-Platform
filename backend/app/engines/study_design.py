"""研究设计自动识别（T-FEAT 组间比较）。

输入列画像（validation 阶段写入 DB 的 column_profile），输出：
- ``design``: ``group_comparison`` | ``prediction`` | ``survival`` | ``unknown``
- 角色：分组列（暴露/干预）、结局列表（按临床优先级排序）、候选混杂、标识符/时间列
- 每个判断附 reason 与 confidence，供前端确认页展示（不替研究者做决定）。

路由优先级（docs 更新：docs/08 §1.5 研究设计识别）：
  1. 成对 随访时间 + 事件列（语义 FollowUp + Event）      → survival
  2. 存在 Group 列（2–3 类，每组≥MIN_GROUP_N）且存在结局指标列 → group_comparison
  3. 存在 Label 语义列（二值 → classification，连续 → regression） → prediction
  4. 都不满足                                                 → unknown（前端让用户手动选）

分层纪律：engines 只依赖数据处理库，禁止 import fastapi/celery/sqlalchemy。
"""

from dataclasses import dataclass, field
from typing import Any

import pandas as pd

from app.engines.columns import infer_dtype

# ---------- 词典 ----------

# 结局指标列名提示：连续型临床终点（时间/天数/评分/变化/量）
_OUTCOME_METRIC_HINTS_ZH = (
    "时间",
    "天数",
    "评分",
    "指数",
    "变化",
    "差值",
    "改变",
    "下降",
    "升高",
    "住院",
    "出血",
    "失血",
    "引流量",
    "费用",
    "满意度",
    "疼痛",
    "评分变化",
    "发生率",
    "并发症",
    "阳性率",
    "缓解率",
    "有效率",
)
_OUTCOME_METRIC_HINTS_EN = (
    "time",
    "days",
    "los",
    "score",
    "index",
    "change",
    "delta",
    "delta_",
    "duration",
    "cost",
    "blood_loss",
    "drainage",
    "pain",
    "vas",
    "rate",
    "incidence",
)
# 主要结局权重（命中这些词的结局排在前面）
_PRIMARY_HINTS = ("首次", "主要", "primary", "first", "总住院", "术后住院", "total_los", "post_los")
# 二分类结局提示（有/无、是否）
_BINARY_OUTCOME_HINTS = ("有/无", "是否", "发生", "并发症", "yes/no")
# 术前/基线前缀：这些是协变量而非结局（术前Barthel指数是基线，出院时Barthel指数是结局）
_BASELINE_PREFIXES = (
    "术前",
    "基线",
    "入院时",
    "pre_",
    "preop",
    "baseline",
    "initial",
    "第1天",
    "入院前",
)
# 术后/随访后缀：明确是结局
_POST_PREFIXES = ("术后", "出院", "随访", "post", "postop", "discharge", "final")
# 这些列名永远是标识符/序号，不作任何角色
_ID_NAME_HINTS = ("序号", "编号", "id", "_id", "no.", "num", "index", "患者id", "病历")
# 这些列永远不是结局（标识符、日期、序号）
_NEVER_OUTCOME_SEMANTICS = ("Age", "Gender", "Diagnosis", "FollowUp", "Event", "Group")
# 基线/混杂变量提示：用于自动挑选协变量
_BASELINE_HINTS_ZH = (
    "年龄",
    "性别",
    "BMI",
    "高血压",
    "糖尿病",
    "高脂",
    "冠心病",
    "房颤",
    "吸烟",
    "饮酒",
    "史",
    "分级",
    "程度",
    "侧别",
)
_BASELINE_HINTS_EN = (
    "age",
    "sex",
    "gender",
    "bmi",
    "htn",
    "dm",
    "smok",
    "alcohol",
    "history",
    "grade",
    "stage",
    "side",
)

MIN_GROUP_N = 10  # 每组最少样本
MAX_OUTCOMES = 6  # 最多自动选 6 个结局，避免多重比较失控
MIN_BASELINE_N = 30  # 调整回归最少完整病例


@dataclass
class StudyDesign:
    design: str  # group_comparison | prediction | survival | unknown
    confidence: float
    reason: str
    group_col: str | None = None
    group_levels: list[str] = field(default_factory=list)
    outcomes: list[dict[str, Any]] = field(default_factory=list)  # [{column, kind, primary}]
    label_col: str | None = None  # prediction 用
    task_type: str | None = None  # prediction/survival 用
    time_col: str | None = None
    event_col: str | None = None
    baseline_cols: list[str] = field(default_factory=list)  # 候选混杂/基线变量
    excluded_cols: list[str] = field(default_factory=list)  # 标识符/日期等
    warnings: list[str] = field(default_factory=list)
    n_total: int = 0  # 样本量（确认页展示；profile-only 识别时为 0）

    def to_dict(self) -> dict[str, Any]:
        return {
            "design": self.design,
            "confidence": round(self.confidence, 2),
            "reason": self.reason,
            "n_total": self.n_total,
            "group_col": self.group_col,
            "group_levels": self.group_levels,
            "outcomes": self.outcomes,
            "label_col": self.label_col,
            "task_type": self.task_type,
            "time_col": self.time_col,
            "event_col": self.event_col,
            "baseline_cols": self.baseline_cols,
            "excluded_cols": self.excluded_cols,
            "warnings": self.warnings,
        }


def _name(name: object) -> str:
    return str(name) if name is not None else ""


def _lower(name: object) -> str:
    return _name(name).lower()


def _has_any(haystack: str, hints: tuple[str, ...]) -> bool:
    return any(h in haystack for h in hints)


def _is_numeric_profile(p: dict[str, Any]) -> bool:
    """连续列，或取值全为数字的有序分类列（如离散录入的评分指数）。"""
    if p.get("inferred_type") == "continuous":
        return True
    return bool(p.get("numeric_like"))


def _is_binary_profile(p: dict[str, Any]) -> bool:
    return int(p.get("unique", 0) or 0) == 2


def _is_identifier(p: dict[str, Any]) -> bool:
    """序号/日期/文本列不作任何角色。

    注意：连续数值列（如住院天数）天然高基数，不能按唯一值比例判为标识符；
    只有非数值类型（id/datetime/text）才走此判断。
    """
    if p.get("inferred_type") in ("id", "datetime", "text"):
        return True
    low = _lower(p.get("name"))
    if low.strip() in _ID_NAME_HINTS or any(low == h for h in _ID_NAME_HINTS):
        return True
    if p.get("inferred_type") == "continuous":
        return False
    return (
        bool(p.get("unique"))
        and bool(p.get("n_rows"))
        and int(p["unique"]) >= int(p["n_rows"]) * 0.95
    )


def _n_rows(profile: list[dict[str, Any]], df: pd.DataFrame | None) -> int:
    if df is not None:
        return len(df)
    first = profile[0] if profile else {}
    return int(first.get("n_rows", 0) or 0)


# ---------- 主入口 ----------


def detect_study_design(
    profile: list[dict[str, Any]],
    df: pd.DataFrame | None = None,
) -> StudyDesign:
    """从列画像（可选拆 DataFrame 用于精确计数）识别研究设计与角色。"""
    n_rows = _n_rows(profile, df)
    semantics = {_name(p.get("name")): p.get("semantic") for p in profile}
    by_name = {_name(p.get("name")): p for p in profile}

    # 1) survival：成对 FollowUp + Event
    time_cols = [k for k, v in semantics.items() if v == "FollowUp"]
    event_cols = [k for k, v in semantics.items() if v == "Event"]
    if time_cols and event_cols:
        return StudyDesign(
            design="survival",
            confidence=0.92,
            reason=f"检测到随访时间列「{time_cols[0]}」与事件列「{event_cols[0]}」，符合队列/生存分析设计",
            task_type="survival",
            time_col=time_cols[0],
            event_col=event_cols[0],
            baseline_cols=_baseline_cols(profile, exclude=set(time_cols + event_cols)),
            excluded_cols=_excluded_cols(profile),
        )

    # 2) group_comparison：Group 列 + 连续/二值结局指标
    group_col, group_levels, group_warn = _pick_group(profile, df, n_rows)
    outcomes = _pick_outcomes(profile, exclude={group_col} if group_col else set())
    if group_col and outcomes:
        baseline = _baseline_cols(profile, exclude={group_col, *[o["column"] for o in outcomes]})
        primary_count = sum(1 for o in outcomes if o["primary"])
        return StudyDesign(
            design="group_comparison",
            confidence=0.9 if primary_count else 0.8,
            reason=(
                f"检测到分组/干预列「{group_col}」（{', '.join(group_levels)}）与 "
                f"{len(outcomes)} 个结局指标列（如「{outcomes[0]['column']}」），"
                "符合组间比较/对照研究设计"
            ),
            group_col=group_col,
            group_levels=group_levels,
            outcomes=outcomes,
            baseline_cols=baseline,
            excluded_cols=_excluded_cols(profile),
            warnings=[w for w in group_warn if w],
        )

    # 3) prediction：Label 语义列
    labels = [k for k, v in semantics.items() if v == "Label"]
    if labels:
        lab = labels[0]
        p = by_name.get(lab, {})
        is_binary = _is_binary_profile(p) or not _is_numeric_profile(p)
        task = "classification" if is_binary else "regression"
        return StudyDesign(
            design="prediction",
            confidence=0.85,
            reason=f"检测到结局列「{lab}」，按预测建模处理（{task}）",
            label_col=lab,
            task_type=task,
            baseline_cols=_baseline_cols(profile, exclude={lab}),
            excluded_cols=_excluded_cols(profile),
        )

    # 4) unknown
    return StudyDesign(
        design="unknown",
        confidence=0.0,
        reason="未识别到分组列、结局列或随访/事件列，请手动指定研究设计",
        baseline_cols=_baseline_cols(profile, exclude=set()),
        excluded_cols=_excluded_cols(profile),
    )


# ---------- 角色挑选 ----------


def _pick_group(
    profile: list[dict[str, Any]], df: pd.DataFrame | None, n_rows: int
) -> tuple[str | None, list[str], list[str]]:
    warns: list[str] = []
    # 优先用存储的 Group 语义；旧数据集的 profile 可能是 Group 语义引入前校验的，
    # 此时按列名词典 + 取值 2–3 类 兜底重新判断。
    candidates = [p for p in profile if p.get("semantic") == "Group"]
    if not candidates:
        from app.engines.columns import SEMANTIC_DICT

        hints = tuple(a.lower() for a in SEMANTIC_DICT["Group"])
        for p in profile:
            low = _lower(p.get("name"))
            if _is_identifier(p):
                continue
            if not _has_any(low, hints):
                continue
            un = int(p.get("unique", 0) or 0)
            if 2 <= un <= 3:
                candidates.append(p)
    if not candidates:
        return None, [], []
    # 多个 Group 列时优先取值恰好 2 类的（典型干预对照），再按列序
    candidates.sort(key=lambda p: (abs(int(p.get("unique", 0) or 0) - 2), profile.index(p)))
    p = candidates[0]
    col = _name(p["name"])
    levels: list[str] = []
    if df is not None and col in df.columns:
        counts = df[col].value_counts()
        levels = [str(k) for k in counts.index.tolist()]
        small = [str(k) for k, v in counts.items() if v < MIN_GROUP_N]
        if small:
            warns.append(
                f"分组「{col}」中 {', '.join(small)} 组样本 <{MIN_GROUP_N}，组间检验效能不足"
            )
    else:
        levels = []
        un = int(p.get("unique", 0) or 0)
        if un and n_rows:
            warns.append(f"分组「{col}」共 {un} 组；请确认每组样本量")
    return col, levels, warns


def _pick_outcomes(profile: list[dict[str, Any]], exclude: set[str]) -> list[dict[str, Any]]:
    """结局指标列：连续列命中结局词；或二值列命中并发症/发生等词。按主要结局优先。"""
    out: list[dict[str, Any]] = []
    for p in profile:
        col = _name(p.get("name"))
        if not col or col in exclude or _is_identifier(p):
            continue
        if p.get("semantic") in _NEVER_OUTCOME_SEMANTICS:
            # Label 语义的二值列（如 术中并发症）可作为二分类结局
            is_label_binary = (
                p.get("semantic") == "Label"
                and _is_binary_profile(p)
                and not _is_numeric_profile(p)
            )
            if is_label_binary:
                pass
            else:
                continue
        low = _lower(col)
        metric_hit = _has_any(low, _OUTCOME_METRIC_HINTS_ZH) or _has_any(
            low, _OUTCOME_METRIC_HINTS_EN
        )
        binary_hit = _is_binary_profile(p) and _has_any(low, _BINARY_OUTCOME_HINTS)
        if _has_any(low, _BASELINE_PREFIXES):
            continue  # 术前/基线列是协变量，进 baseline_cols 而非 outcomes
        if _is_numeric_profile(p) and metric_hit:
            kind = "continuous"
        elif binary_hit and not _is_numeric_profile(p):
            kind = "binary"
        else:
            continue
        out.append({"column": col, "kind": kind, "primary": _has_any(low, _PRIMARY_HINTS)})
    out.sort(key=lambda o: (not o["primary"],))
    return out[:MAX_OUTCOMES]


def _baseline_cols(profile: list[dict[str, Any]], exclude: set[str]) -> list[str]:
    """候选基线/混杂：命中基线词的列，排除分组/结局/标识符。"""
    cols: list[str] = []
    for p in profile:
        col = _name(p.get("name"))
        if not col or col in exclude or _is_identifier(p) or p.get("semantic") == "Group":
            continue
        low = _lower(col)
        baseline_hit = _has_any(low, _BASELINE_HINTS_ZH) or _has_any(low, _BASELINE_HINTS_EN)
        pre_hit = _has_any(low, _BASELINE_PREFIXES)
        if baseline_hit or pre_hit:
            cols.append(col)
    return cols


def _excluded_cols(profile: list[dict[str, Any]]) -> list[str]:
    return [_name(p["name"]) for p in profile if _is_identifier(p)]


def design_from_dataframe(df: pd.DataFrame) -> StudyDesign:
    """便捷入口：直接从 DataFrame 构建画像后识别（用于脚本/测试）。"""
    profile = []
    for col in df.columns:
        s = df[col]
        from app.engines.columns import recognize_semantic

        sem = recognize_semantic(str(col), s)
        num = pd.to_numeric(s, errors="coerce")
        nn = int(s.notna().sum())
        numeric_like = bool(nn) and float(num.notna().sum()) / float(nn) >= 0.95
        profile.append(
            {
                "name": str(col),
                "inferred_type": infer_dtype(s),
                "semantic": sem.semantic,
                "unique": int(s.nunique()),
                "n_rows": len(df),
                "min": num.min() if infer_dtype(s) == "continuous" else None,
                "max": num.max() if infer_dtype(s) == "continuous" else None,
                "numeric_like": numeric_like,
            }
        )
    design = detect_study_design(profile, df)
    design.n_total = len(df)
    return design
