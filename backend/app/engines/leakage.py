"""Deterministic P0 leakage and prediction-time checks.

This module is deliberately independent from API, Celery and ORM layers. It emits
structured evidence; callers decide whether a finding blocks a run or requires
explicit researcher confirmation.
"""

from dataclasses import dataclass, field
from typing import Any

import pandas as pd


@dataclass(frozen=True)
class LeakageFinding:
    code: str
    severity: str
    message: str
    columns: tuple[str, ...] = ()
    evidence: dict[str, Any] = field(default_factory=dict)
    recommended_action: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "columns": list(self.columns),
            "evidence": self.evidence,
            "recommended_action": self.recommended_action,
        }


@dataclass(frozen=True)
class LeakageInspection:
    findings: tuple[LeakageFinding, ...]

    @property
    def has_blocking_issue(self) -> bool:
        return any(f.severity == "blocker" for f in self.findings)

    @property
    def has_gate_issue(self) -> bool:
        """updateplan §72：blocker 或 critical 级发现触发人工门（Exploratory Mode 确认）。"""
        return any(f.severity in ("blocker", "critical") for f in self.findings)

    def to_dict(self) -> dict[str, Any]:
        return {
            "findings": [f.to_dict() for f in self.findings],
            "has_blocking_issue": self.has_blocking_issue,
            "has_gate_issue": self.has_gate_issue,
        }


def _normalized(name: str) -> str:
    return "".join(ch.lower() for ch in str(name) if ch.isalnum())


# updateplan §24：日期派生目标与日期族特征的归一化词表（中英文）
_DATE_TARGET_TOKENS = (
    "monthgroup",
    "dategroup",
    "yeargroup",
    "seasongroup",
    "quartergroup",
    "weekgroup",
    "daygroup",
    "月份分组",
    "日期分组",
)
_DATE_FEATURE_TOKENS = (
    "month",
    "year",
    "season",
    "quarter",
    "week",
    "day",
    "date",
    "jieqi",
    "月份",
    "日期",
    "年份",
    "季节",
    "季度",
    "节气",
)


_NAME_GENERIC_TOKENS = {
    "status",
    "result",
    "group",
    "final",
    "flag",
    "type",
    "code",
    "class",
    "level",
    "value",
}


def _name_tokens(name: str) -> set[str]:
    """按非字母数字切词并小写（diabetes_result → {diabetes, result}）。"""
    token, tokens = [], []
    for ch in str(name).lower():
        if ch.isalnum():
            token.append(ch)
        elif token:
            tokens.append("".join(token))
            token = []
    if token:
        tokens.append("".join(token))
    return set(tokens)


def _name_similarity_columns(df: pd.DataFrame, target_col: str) -> list[str]:
    """§21：与目标共享非通用词根（长度 ≥3）的特征 → 疑似语义泄漏。

    双向子串或共享词根均命中；通用词（status/result/group 等）不构成证据，
    避免 month_group / date_group 类假阳性（该场景由 DATE_DERIVED_TARGET 覆盖）。
    """
    norm_target = _normalized(target_col)
    target_tokens = {t for t in _name_tokens(target_col) if len(t) >= 3} - _NAME_GENERIC_TOKENS
    if len(norm_target) < 3:
        return []
    hits: list[str] = []
    for col in df.columns:
        if col == target_col:
            continue
        norm = _normalized(str(col))
        if len(norm) < 3:
            continue
        if norm_target in norm or norm in norm_target:
            hits.append(str(col))
            continue
        feature_tokens = {t for t in _name_tokens(str(col)) if len(t) >= 3} - _NAME_GENERIC_TOKENS
        if target_tokens & feature_tokens:
            hits.append(str(col))
    return hits


def _date_derived_target_columns(df: pd.DataFrame, target_col: str) -> list[str]:
    """§24：目标名为日期派生词，且存在日期族特征列 → 返回这些特征列。"""
    norm_target = _normalized(target_col)
    if not any(tok in norm_target for tok in _DATE_TARGET_TOKENS):
        return []
    hits: list[str] = []
    for col in df.columns:
        if col == target_col:
            continue
        norm = _normalized(str(col))
        if any(tok in norm for tok in _DATE_FEATURE_TOKENS):
            hits.append(str(col))
    return hits


def _target_proxy_columns(df: pd.DataFrame, target_col: str) -> list[str]:
    target = df[target_col]
    proxies: list[str] = []
    for col in df.columns:
        if col == target_col:
            continue
        series = df[col]
        if len(series) != len(target):
            continue
        if series.equals(target):
            proxies.append(str(col))
            continue
        if pd.api.types.is_numeric_dtype(series) and pd.api.types.is_numeric_dtype(target):
            corr = series.corr(target)
            if pd.notna(corr) and abs(float(corr)) >= 0.999999:
                proxies.append(str(col))
    return proxies


def inspect_leakage(
    df: pd.DataFrame,
    *,
    target_col: str,
    group_col: str | None = None,
    prediction_time_col: str | None = None,
    feature_time_columns: dict[str, Any] | None = None,
    temporal: bool = False,
    cv_strategy: str = "kfold",
    excluded_columns: set[str] | None = None,
) -> LeakageInspection:
    """Inspect target proxies, repeated groups and prediction-time violations.

    ``feature_time_columns`` contains already-resolved availability timestamps or
    comparable values. The engine does not guess clinical dates from free text.
    ``cv_strategy`` 决定重复患者发现的严重度：group-aware 策略（group_kfold /
    stratified_group_kfold）下降为 warning，随机策略下为 critical。
    ``excluded_columns``：用户在预处理里明确 drop 的列。只有 SINGLE_FEATURE_DOMINANCE
    尊重它——该规则的推荐动作是"移除后重跑"，若检查仍看被 drop 的列，用户照做后
    门禁依然拦截，形成死循环。其他规则（TARGET_PROXY / DATE_DERIVED_TARGET 等）
    仍看原始数据，它们检测的是"数据里存在什么"而非"用什么建模"。
    """
    findings: list[LeakageFinding] = []
    group_aware_cv = cv_strategy in {"group_kfold", "stratified_group_kfold", "group_shuffle_split"}
    if target_col not in df.columns:
        findings.append(
            LeakageFinding(
                "TARGET_COLUMN_MISSING", "blocker", f"目标列 {target_col} 不存在", (target_col,)
            )
        )
        return LeakageInspection(tuple(findings))

    proxies = _target_proxy_columns(df, target_col)
    if proxies:
        findings.append(
            LeakageFinding(
                "TARGET_PROXY",
                "blocker",
                "检测到与目标完全相同或近乎完全相关的候选预测变量",
                tuple(proxies),
                {"target_col": target_col, "correlation_threshold": 0.999999},
                "确认变量是否为结局直接记录、结局后变量或数据复制；在预测前不可用时移除。",
            )
        )

    name_hits = [c for c in _name_similarity_columns(df, target_col) if c not in proxies]
    if name_hits:
        findings.append(
            LeakageFinding(
                "NAME_SIMILARITY",
                "warning",
                f"特征名与目标 {target_col} 相似，疑似语义泄漏（名称含目标词根）",
                tuple(name_hits),
                {"target_col": target_col, "rule": "normalized_substring"},
                "确认这些变量是否由目标派生或记录于结局之后；如是则移除。",
            )
        )

    date_hits = _date_derived_target_columns(df, target_col)
    if date_hits:
        findings.append(
            LeakageFinding(
                "DATE_DERIVED_TARGET",
                "critical",
                f"目标 {target_col} 疑似可由日期族变量确定性重建，AUC 可能反映目标重建而非预测能力",
                tuple(date_hits),
                {"target_col": target_col, "rule": "date_family_tokens"},
                "核查目标定义与日期变量的派生关系；建模前移除可重建目标的日期族变量，"
                "或在报告中明确标注性能可能虚高。",
            )
        )

    # 单变量主导：任一数值预测变量单独对目标的 CV AUC ≥ 阈值 → 几乎必然是结局的定义
    # 变量、结局后测量或数据复制，而不是合法预测因子。这是不依赖列名的判据——
    # 真实数据 2027-01-02：用 UA 预测 hyperuricemia（UA 本身按阈值定义了该结局）得
    # AUC 0.99，TARGET_PROXY（相关 0.999999）与 NAME_SIMILARITY 都不触发，平台把
    # 循环论证当成了"主指标最高"的推荐结果。
    dominant = _single_feature_dominance(
        df.drop(columns=[c for c in (excluded_columns or set()) if c in df.columns]),
        target_col,
    )
    if dominant:
        worst_col, worst_auc, hits = dominant
        findings.append(
            LeakageFinding(
                "SINGLE_FEATURE_DOMINANCE",
                "blocker",
                f"变量「{worst_col}」单独即可预测目标（单变量 AUC={worst_auc:.3f}）："
                f"它很可能是结局的定义变量或结局后测量，不是合法预测因子",
                tuple(c for c, _ in hits),
                {
                    "target_col": target_col,
                    "single_feature_auc": {c: round(a, 4) for c, a in hits},
                    "threshold": _SINGLE_FEATURE_AUC_BLOCKER,
                },
                "检查该变量是否由结局按阈值定义（如 UA→高尿酸血症）、是否在结局之后测量，"
                "或是否是结局的直接记录；若是，从预测变量中移除后重跑。当前性能数字不可用于结论。",
            )
        )

    if group_col and group_col in df.columns:
        duplicate_groups = int(df[group_col].duplicated(keep=False).sum())
        if duplicate_groups:
            # T-FIX：有重复患者却用随机 KFold → 患者级泄漏是项目自承认的 Critical 债务。
            # 升级为 critical 触发人工门；group-aware 策略下保留 warning。
            severity = "warning" if group_aware_cv else "critical"
            findings.append(
                LeakageFinding(
                    "DUPLICATE_PATIENT",
                    severity,
                    "同一患者/组出现多条记录，随机切分会造成患者级泄漏风险"
                    if not group_aware_cv
                    else "同一患者/组出现多条记录（已使用 group-aware 验证）",
                    (group_col,),
                    {
                        "group_col": group_col,
                        "duplicate_rows": duplicate_groups,
                        "duplicate_groups": int(
                            df.loc[df[group_col].duplicated(keep=False), group_col].nunique()
                        ),
                        "cv_strategy": cv_strategy,
                    },
                    "使用 group-aware validation，并确认重复记录代表独立时间点还是重复录入。"
                    if not group_aware_cv
                    else "确认重复记录代表独立时间点还是重复录入。",
                )
            )

    # T-FIX：未配置 group_col 时，自动探测「ID 样列」（多行共享同一取值）。
    # 此前只认 patient_id 等固定名字；真实数据常叫「病历号」「住院号」「身份证」
    # 或干脆是序号。随机 KFold + 重复 ID = 患者级泄漏，必须触发人工门。
    if not group_col:
        for col in df.columns:
            if col == target_col:
                continue
            s = df[col].dropna()
            if len(s) < 30:
                continue
            nunique = int(s.nunique())
            # ID 样：取值 2–N/2 个（既非常量也非近唯一），且存在重复
            if not (2 <= nunique <= len(s) // 2):
                continue
            dup_rows = int(s.duplicated(keep=False).sum())
            if dup_rows / len(s) < 0.10:
                continue
            name_low = _normalized(str(col))
            name_id_like = name_low in {
                "patientid",
                "subjectid",
                "personid",
                "患者id",
                "患者编号",
                "病历号",
                "住院号",
                "id",
                "序号",
            } or name_low.endswith("id")
            # 名字像 ID 且重复比例高 → critical；否则只给 info 提示
            if name_id_like and dup_rows / len(s) >= 0.30:
                findings.append(
                    LeakageFinding(
                        "PATIENT_ID_NOT_CONFIGURED",
                        "critical",
                        f"检测到患者标识列 {col}（{dup_rows} 行重复），但未配置 group_col；"
                        "随机切分会把同一患者分到训练/验证两侧",
                        (str(col),),
                        {
                            "duplicate_rows": dup_rows,
                            "unique_values": nunique,
                            "cv_strategy": cv_strategy,
                        },
                        "将该列配置为 group_col 并使用 group-aware 验证（GroupKFold）。",
                    )
                )
                break

    if temporal and not prediction_time_col:
        findings.append(
            LeakageFinding(
                "PREDICTION_TIME_UNDEFINED",
                "blocker",
                "时间相关分析未定义 prediction time，无法判断预测变量在时点上是否可用",
                (),
                {},
                "提供 time-zero/prediction_time 列，并指定时间感知验证策略。",
            )
        )
    if prediction_time_col and prediction_time_col not in df.columns:
        findings.append(
            LeakageFinding(
                "PREDICTION_TIME_MISSING",
                "blocker",
                f"prediction time 列 {prediction_time_col} 不存在",
                (prediction_time_col,),
                {},
                "核对时间列名称或补充分析计划中的 prediction time 定义。",
            )
        )

    if prediction_time_col and feature_time_columns:
        prediction_times = pd.to_datetime(df[prediction_time_col], errors="coerce")
        for col, available_at in feature_time_columns.items():
            if col not in df.columns:
                continue
            availability = pd.to_datetime(available_at, errors="coerce")
            if pd.isna(availability):
                continue
            future_rows = int((availability > prediction_times).sum())
            if future_rows:
                findings.append(
                    LeakageFinding(
                        "FUTURE_FEATURE",
                        "blocker",
                        f"变量 {col} 在 prediction time 之后才可获得",
                        (col, prediction_time_col),
                        {"future_rows": future_rows, "available_at": str(availability)},
                        "移除该变量或重新定义预测时点；不得将未来信息用于当前预测。",
                    )
                )

    return LeakageInspection(tuple(findings))


# ---------------------------------------------------------------------------
# 研究设计方向性检查（T-FIX：因果倒置守门）
# ---------------------------------------------------------------------------

# 上游/干预词：目标列名命中这些词 → 目标很可能是分组/暴露，而非结局
_UPSTREAM_TARGET_TOKENS = (
    "分组",
    "组别",
    "入组",
    "入路",
    "干预",
    "治疗",
    "arm",
    "group",
    "treatment",
    "cohort",
    "arm_group",
    "study_arm",
)
# 下游/结局后词：特征列名命中这些词 → 该变量在目标之后测量（时序上在下游）
_DOWNSTREAM_FEATURE_TOKENS = (
    "术后",
    "出院",
    "随访",
    "预后",
    "转归",
    "结局后",
    "post",
    "postop",
    "discharge",
    "follow",
    "final",
    "outcome",
    "after",
    "post_",
)
# 下游变量可分数阈值：AUC 越高越说明"结局"被其下游变量决定（因果倒置）
_DOWNSTREAM_AUC_BLOCKER = 0.90
_DOWNSTREAM_AUC_CRITICAL = 0.80


# 单变量 AUC ≥ 此值即视为结局定义/结局后变量（blocker）。0.95 低于 1.0 以容忍少量
# 缺失/四舍五入造成的噪声，但高于任何合法预测因子在临床数据中能达到的水平
# （年龄、性别等强预测因子单变量 AUC 通常 0.65–0.80）。
_SINGLE_FEATURE_AUC_BLOCKER = 0.95
_SINGLE_FEATURE_AUC_CAP = 200_000  # 计算采样上限，大样本下 AUC 已稳定


def _single_feature_dominance(
    df: pd.DataFrame, target_col: str
) -> tuple[str, float, list[tuple[str, float]]] | None:
    """对每个数值列单独算其对目标的 ROC AUC（无需 CV：单变量 AUC 是变量的内禀属性）。

    返回 (最强列, 其 AUC, 全部超阈值列表) 或 None。大样本按确定性采样封顶以控制耗时。
    """
    import numpy as np
    from sklearn.metrics import roc_auc_score

    y = pd.Categorical(df[target_col]).codes
    if len(set(y)) != 2:
        return None
    rng = np.random.default_rng(42)
    n = len(df)
    idx = (
        rng.choice(n, size=_SINGLE_FEATURE_AUC_CAP, replace=False)
        if n > _SINGLE_FEATURE_AUC_CAP
        else None
    )
    y_s = y if idx is None else y[idx]
    hits: list[tuple[str, float]] = []
    for col in df.columns:
        if col == target_col:
            continue
        s = df[col]
        if not pd.api.types.is_numeric_dtype(s):
            continue
        x = pd.to_numeric(s, errors="coerce").to_numpy(dtype=float)
        if idx is not None:
            x = x[idx]
        mask = np.isfinite(x)
        if mask.sum() < 50 or len(set(y_s[mask])) != 2:
            continue
        # 支持度下限：one-hot 后的稀有类别若恰好在阳性中出现、在阴性中不出现，
        # 小样本下 AUC 会虚高；要求该列正负两向都至少有 50 个样本
        if min(int((x[mask] > x[mask].mean()).sum()), int((x[mask] <= x[mask].mean()).sum())) < 50:
            continue
        try:
            auc = float(roc_auc_score(y_s[mask], x[mask]))
        except ValueError:
            # 常数列或单类别子集：sklearn 拒绝计算，该列无信息，跳过即可
            continue
        auc = max(auc, 1 - auc)  # 方向无关：负相关同样是"能预测"
        if auc >= _SINGLE_FEATURE_AUC_BLOCKER:
            hits.append((str(col), auc))
    if not hits:
        return None
    hits.sort(key=lambda t: -t[1])
    return hits[0][0], hits[0][1], hits


def _downstream_features(df: pd.DataFrame, target_col: str) -> list[str]:
    hits = []
    for col in df.columns:
        if col == target_col:
            continue
        low = str(col).lower().replace("\n", "")
        if any(tok in low for tok in _DOWNSTREAM_FEATURE_TOKENS):
            hits.append(str(col))
    return hits


def _target_looks_upstream(target_col: str) -> bool:
    low = str(target_col).lower().replace("\n", "")
    return any(tok in low for tok in _UPSTREAM_TARGET_TOKENS)


def _separability_auc(df: pd.DataFrame, target: pd.Series, features: list[str]) -> float | None:
    """用下游特征预测目标的样本外 AUC（交叉验证，确定性 seed）。"""
    import numpy as np
    from sklearn.linear_model import LogisticRegression
    from sklearn.model_selection import StratifiedKFold, cross_val_score
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    y = pd.Categorical(target).codes
    if len(set(y)) != 2:
        return None
    X = df[features].copy()
    for c in X.columns:
        X[c] = pd.to_numeric(X[c], errors="coerce")
    X_num = X.fillna(X.median(numeric_only=True)).to_numpy(dtype=float)
    n_min = int(np.bincount(y).min())
    if n_min < 10:
        return None
    cv = StratifiedKFold(n_splits=min(5, n_min), shuffle=True, random_state=42)
    model = make_pipeline(StandardScaler(), LogisticRegression(max_iter=1000, random_state=42))
    try:
        scores = cross_val_score(model, X_num, y, cv=cv, scoring="roc_auc")
    except Exception:
        return None
    return float(scores.mean())


def inspect_design_direction(
    df: pd.DataFrame, *, target_col: str, task_type: str
) -> LeakageInspection:
    """检测「因果倒置」：把干预/分组变量当结局，再用术后/随访等下游变量去预测它。

    这类错误不会触发 TARGET_PROXY（没有单一变量与目标完全相同），但在方法学上
    同样致命——得到的 AUC 越高，说明用结局反推分组越成功，结论完全不可用。
    规则：目标列名命中上游词 且 存在下游时序特征 且 下游特征对目标的 CV AUC
    ≥ 阈值。AUC 为真实计算值。
    """
    findings: list[LeakageFinding] = []
    if task_type != "classification" or target_col not in df.columns:
        return LeakageInspection(tuple(findings))
    if not _target_looks_upstream(target_col):
        return LeakageInspection(tuple(findings))
    downstream = _downstream_features(df, target_col)
    if not downstream:
        return LeakageInspection(tuple(findings))
    auc = _separability_auc(df, df[target_col], downstream)
    if auc is None or auc < _DOWNSTREAM_AUC_CRITICAL:
        return LeakageInspection(tuple(findings))
    severity = "blocker" if auc >= _DOWNSTREAM_AUC_BLOCKER else "critical"
    findings.append(
        LeakageFinding(
            "CAUSAL_INVERSION",
            severity,
            f"目标列「{target_col}」疑似分组/干预变量，却被 {len(downstream)} 个术后/随访变量"
            f"高度预测（CV AUC={auc:.3f}）：这是因果倒置，不是模型性能",
            (target_col, *downstream),
            {"target_col": target_col, "downstream_features": downstream, "cv_auc": round(auc, 4)},
            "将「分组/干预」列设为暴露变量，改用组间比较研究设计（平台支持自动路由）；"
            "或把结局改为真正的临床终点（如术后首次下床时间、住院天数）。",
        )
    )
    return LeakageInspection(tuple(findings))
