"""组间比较统计引擎（T-FEAT；STROBE/CONSORT 风格的对照研究分析）。

对「分组列 + 结局列表 + 基线协变量」自动完成：
1. Table 1 基线表（按组分层 + 组间检验 + 标准化均数差 SMD）
2. 每个结局的单变量检验 + 效应量（含 95% CI）
3. 调整回归（outcome ~ group + confounders），输出未调整 vs 调整效应
4. 多结局 p 值校正（主要结局 Holm，次要结局 BH）
5. 亚组分析（基线变量分层下的效应 + 交互 p）

设计原则：
- 检验选择由分布决定（Shapiro-Wilk + 样本量），不假设正态；
- 效应量必报（期刊要求），CI 用 bootstrap 或解析公式；
- 所有数值真实计算，缺失数据按完整病例处理并报告 n_used；
- 分层纪律：engines 禁止 import fastapi/celery/sqlalchemy。
"""

from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd
from numpy.typing import NDArray
from scipy import stats

from app.engines.multiple_testing import adjust_pvalues
from app.engines.reporting.effect_size import cohens_d

ALPHA = 0.05
NORMAL_P = 0.10  # Shapiro-Wilk p 阈值（宽松，n<30 时更保守）
MIN_CELL = 5  # 期望频数 <5 → Fisher
MAX_BASELINE_CONFOUNDERS = 8  # 调整回归最多纳入的协变量数（避免过拟合）
EPV_MIN = 10  # 每变量事件数下限
MIN_BASELINE_N = 30  # 调整回归最少完整病例
MIN_SUBGROUP_N = 20  # 亚组每层最少样本


# ---------- 数据结构 ----------


@dataclass
class OutcomeResult:
    column: str
    kind: str  # continuous | binary
    primary: bool
    n_used: int
    group_stats: dict[str, Any]  # {level: {n, mean, sd, median, q1, q3, events, rate}}
    test: str
    statistic: float | None
    p_value: float | None
    p_adjusted: float | None
    correction: str
    effect: dict[str, Any]  # {measure, value, ci_lower, ci_upper, label}
    adjusted: dict[str, Any] | None  # {effect, ci_lower, ci_upper, p_value, confounders, n_used}
    adjusted_note: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "column": self.column,
            "kind": self.kind,
            "primary": self.primary,
            "n_used": self.n_used,
            "group_stats": self.group_stats,
            "test": self.test,
            "statistic": self.statistic,
            "p_value": self.p_value,
            "p_adjusted": self.p_adjusted,
            "correction": self.correction,
            "effect": self.effect,
            "adjusted": self.adjusted,
            "adjusted_note": self.adjusted_note,
        }


@dataclass
class GroupComparisonResult:
    group_col: str
    group_levels: list[str]
    n_total: int
    table1: dict[str, Any]
    outcomes: list[OutcomeResult] = field(default_factory=list)
    subgroup: list[dict[str, Any]] = field(default_factory=list)
    smd: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    baseline_cols: list[str] = field(default_factory=list)  # 实际纳入 Table 1 / 调整的协变量

    def to_dict(self) -> dict[str, Any]:
        return {
            "group_col": self.group_col,
            "group_levels": self.group_levels,
            "n_total": self.n_total,
            "table1": self.table1,
            "outcomes": [o.to_dict() for o in self.outcomes],
            "subgroup": self.subgroup,
            "smd": self.smd,
            "warnings": self.warnings,
            "baseline_cols": self.baseline_cols,
        }


# ---------- 工具 ----------


def _to_numeric(s: pd.Series) -> pd.Series:
    """数值化：兼容 '72岁'、'23.5kg/m²' 等带单位的字符串（剥离非数字后缀）。"""
    if pd.api.types.is_numeric_dtype(s):
        return pd.to_numeric(s, errors="coerce")
    return pd.to_numeric(s.astype(str).str.extract(r"(-?\d+(?:\.\d+)?)")[0], errors="coerce")


def _is_numeric_var(s: pd.Series) -> bool:
    """≥95% 取值可数值化且 >2 个唯一值 → 当连续协变量。"""
    v = _to_numeric(s).dropna()
    return bool(len(v)) and len(v) >= 0.95 * len(s.dropna()) and v.nunique() > 2


def _normal(values: pd.Series) -> bool:
    v = values.dropna().to_numpy(dtype=float)
    if len(v) < 8 or np.nanstd(v) == 0:
        return False
    if len(v) > 5000:  # 大样本 Shapiro 慢且过于敏感
        return True
    try:
        return bool(stats.shapiro(v).pvalue > NORMAL_P)
    except Exception:
        return False


def _fmt_p(p: float | None) -> str:
    if p is None:
        return "n/a"
    return "<0.001" if p < 0.001 else f"{p:.3f}"


def _binary_codes(s: pd.Series) -> pd.Series:
    """是/否、有/无、1/0、yes/no → 0/1（阳性=1）。"""
    mp = {
        "是": 1,
        "否": 0,
        "有": 1,
        "无": 0,
        "yes": 1,
        "no": 0,
        "true": 1,
        "false": 0,
        "阳性": 1,
        "阴性": 0,
    }
    if pd.api.types.is_numeric_dtype(s):
        return pd.to_numeric(s, errors="coerce")
    return s.astype(str).str.strip().str.lower().map({k.lower(): v for k, v in mp.items()})


def _is_normal_or_binary(s: pd.Series) -> bool:
    return s.dropna().nunique() <= 2


def _na_effect(measure: str) -> dict[str, Any]:
    """无法计算时的效应量占位（value/CI 为 None，模板与图表据此显示 n/a）。"""
    return {"measure": measure, "value": None, "ci_lower": None, "ci_upper": None, "label": "n/a"}


def _effect_continuous(
    x: NDArray[np.float64], y: NDArray[np.float64], normal: bool
) -> dict[str, Any]:
    """连续结局效应量：Cohen's d（正态）或 rank-biserial r（非正态），含 95% CI。"""
    if normal:
        d = cohens_d(x, y)
        return {
            "measure": "Cohen's d",
            "value": d.get("d"),
            "ci_lower": d.get("ci_lower"),
            "ci_upper": d.get("ci_upper"),
            "label": f"d={d.get('d'):.2f}" if d.get("d") is not None else "d=n/a",
            "mean_diff": d.get("mean_diff"),
        }
    # rank-biserial r = 1 - 2U/(n1*n2)（U 为 Mann-Whitney U for x）
    try:
        u = float(stats.mannwhitneyu(x, y, alternative="two-sided").statistic)
        r = 2.0 * u / (len(x) * len(y)) - 1.0
        # CI via bootstrap
        rng = np.random.default_rng(42)
        boots = []
        for _ in range(500):
            bx = rng.choice(x, len(x), replace=True)
            by = rng.choice(y, len(y), replace=True)
            bu = float(stats.mannwhitneyu(bx, by, alternative="two-sided").statistic)
            boots.append(2.0 * bu / (len(bx) * len(by)) - 1.0)
        lo, hi = np.percentile(boots, [2.5, 97.5])
        return {
            "measure": "rank-biserial r",
            "value": float(r),
            "ci_lower": float(lo),
            "ci_upper": float(hi),
            "label": f"r={r:.2f}",
            "median_diff": float(np.median(x) - np.median(y)),
        }
    except Exception:
        return {
            "measure": "rank-biserial r",
            "value": None,
            "ci_lower": None,
            "ci_upper": None,
            "label": "r=n/a",
        }


def _effect_binary(a: pd.Series, b: pd.Series, la: str, lb: str) -> dict[str, Any]:
    """二分类结局效应量：OR + RR，含 95% CI（Woolf / log 方法）。"""
    ea, eb = int(a.sum()), int(b.sum())
    na, nb = int(a.notna().sum()), int(b.notna().sum())
    ra = ea / na if na else float("nan")
    rb = eb / nb if nb else float("nan")
    # 2x2: [[ea, na-ea],[eb, nb-eb]]
    table = np.array([[ea, na - ea], [eb, nb - eb]], dtype=float)
    try:
        odds_a = ea / (na - ea) if na - ea > 0 else np.inf
        odds_b = eb / (nb - eb) if nb - eb > 0 else np.inf
        if np.isinf(odds_a) or np.isinf(odds_b) or odds_a == 0 or odds_b == 0:
            # Haldane-Anscombe 校正
            table_c = table + 0.5
            odds_a, odds_b = table_c[0, 0] / table_c[0, 1], table_c[1, 0] / table_c[1, 1]
            se = np.sqrt(np.sum(1.0 / table_c))
        else:
            se = np.sqrt(np.sum(1.0 / np.where(table == 0, 0.5, table)))
        orv = odds_a / odds_b
        ci = (float(np.exp(np.log(orv) - 1.96 * se)), float(np.exp(np.log(orv) + 1.96 * se)))
    except Exception:
        orv, ci = float("nan"), (float("nan"), float("nan"))
    rr = ra / rb if rb and not np.isnan(rb) else float("nan")
    return {
        "measure": "OR",
        "value": float(orv) if not np.isnan(orv) else None,
        "ci_lower": ci[0],
        "ci_upper": ci[1],
        "label": f"OR={orv:.2f} ({ci[0]:.2f}–{ci[1]:.2f})" if not np.isnan(orv) else "OR=n/a",
        "risk_a": float(ra),
        "risk_b": float(rb),
        "rr": float(rr) if not np.isnan(rr) else None,
        "events_a": ea,
        "events_b": eb,
        "n_a": na,
        "n_b": nb,
    }


# ---------- Table 1 + SMD ----------


def compute_table1(
    df: pd.DataFrame, group_col: str, baseline_cols: list[str]
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """按组分层的基线表 + 每个基线变量的 SMD。

    只纳入 ``baseline_cols``（研究设计引擎已排除分组/结局/标识符），避免自动探测
    把序号、日期等逐值铺开。返回 (table1, smd_list)。
    """
    from app.engines.reporting.baseline_table import generate_baseline_table

    cols = [c for c in baseline_cols if c in df.columns and c != group_col]
    cont = [c for c in cols if _is_numeric_var(df[c])]
    cat = [c for c in cols if c not in cont]
    # 连续协变量若带单位字符串（'72岁'），先数值化，表中才能出 mean±SD / 中位数
    work = df.copy()
    for c in cont:
        work[c] = _to_numeric(work[c])
    table = generate_baseline_table(
        work,
        continuous_cols=cont,
        categorical_cols=cat,
        stratify_by=group_col,
        test_difference=True,
    )
    smd_rows: list[dict[str, Any]] = []
    levels = [str(g) for g in df[group_col].dropna().unique()]
    if len(levels) == 2:
        a = df[df[group_col].astype(str) == levels[0]]
        b = df[df[group_col].astype(str) == levels[1]]
        for c in cols:
            smd_rows.append(_smd_for(c, a[c], b[c]))
    return table, smd_rows


def _smd_for(col: str, a: pd.Series, b: pd.Series) -> dict[str, Any]:
    """标准化均数差（连续：Cohen's d；二分类：(p1-p2)/sqrt((p1(1-p1)+p2(1-p2))/2)）。

    二分类列按"较少见的取值 = 阳性"编码（兼容 男/女、是/否 等任意两水平）。
    """
    va = _to_numeric(a).dropna()
    vb = _to_numeric(b).dropna()
    if len(va) and len(vb) and va.nunique() > 2:
        d = cohens_d(va.to_numpy(dtype=float), vb.to_numpy(dtype=float))
        val = d.get("d")
        return {"variable": col, "smd": val, "imbalanced": bool(val is not None and abs(val) > 0.1)}
    both = pd.concat([a, b]).dropna()
    if both.nunique() != 2:
        return {"variable": col, "smd": None, "imbalanced": False}
    # 多分类（3 类）不做 SMD；两水平：较少见者为阳性
    counts = both.value_counts()
    positive = counts.index[-1]
    pa = float((a.dropna() == positive).mean()) if len(a.dropna()) else float("nan")
    pb = float((b.dropna() == positive).mean()) if len(b.dropna()) else float("nan")
    if pd.isna(pa) or pd.isna(pb):
        return {"variable": col, "smd": None, "imbalanced": False}
    pooled = np.sqrt((pa * (1 - pa) + pb * (1 - pb)) / 2)
    val = float((pa - pb) / pooled) if pooled > 0 else 0.0
    return {"variable": col, "smd": val, "imbalanced": bool(abs(val) > 0.1)}


# ---------- 单结局分析 ----------


def _test_continuous(
    x: NDArray[np.float64],
    y: NDArray[np.float64],
    groups: list[NDArray[np.float64]],
    normal: bool,
) -> tuple[str, float | None, float | None]:
    n_groups = len(groups)
    if n_groups == 2:
        if normal:
            r = stats.ttest_ind(x, y, equal_var=False)
            return "Welch t 检验", float(r.statistic), float(r.pvalue)
        r = stats.mannwhitneyu(x, y, alternative="two-sided")
        return "Mann-Whitney U", float(r.statistic), float(r.pvalue)
    if normal:
        r = stats.f_oneway(*groups)
        return "ANOVA", float(r.statistic), float(r.pvalue)
    r = stats.kruskal(*groups)
    return "Kruskal-Wallis", float(r.statistic), float(r.pvalue)


def _test_binary_groups(
    codes_by_group: dict[str, pd.Series],
) -> tuple[str, float | None, float | None]:
    """2 组：χ²（期望频数 ≥5）或 Fisher；>2 组：χ²。"""
    table = np.array(
        [[int(s.sum()), int(s.notna().sum() - s.sum())] for s in codes_by_group.values()],
        dtype=float,
    )
    if table.shape[0] == 2 and table.min() < MIN_CELL:
        r = stats.fisher_exact(table.astype(int))
        # scipy ≥1.15 返回 SignificanceResult(statistic, pvalue)；旧版返回 (oddsratio, p)
        odds, p = (
            (float(r.statistic), float(r.pvalue))
            if hasattr(r, "statistic")
            else (
                float(r[0]),
                float(r[1]),
            )
        )
        return "Fisher 精确检验", odds, p
    chi2, p, _, _ = stats.chi2_contingency(table)
    return "χ² 检验", float(chi2), float(p)


def _summarise(values: pd.Series, normal: bool) -> dict[str, Any]:
    v = values.dropna()
    out: dict[str, Any] = {"n": len(v)}
    if len(v) == 0:
        return out
    if normal:
        out.update(
            mean=float(v.mean()),
            sd=float(v.std(ddof=1)) if len(v) > 1 else 0.0,
            median=float(v.median()),
        )
    else:
        out.update(
            median=float(v.median()),
            q1=float(v.quantile(0.25)),
            q3=float(v.quantile(0.75)),
            mean=float(v.mean()),
        )
    return out


def analyse_outcome(
    df: pd.DataFrame,
    group_col: str,
    outcome: str,
    kind: str,
    confounders: list[str],
    *,
    primary: bool = True,
) -> OutcomeResult:
    """单个结局的完整组间比较：描述统计 + 检验 + 效应量 + 调整回归。"""
    sub = df[[group_col, outcome]].dropna()
    levels = [str(g) for g in sub[group_col].unique()]
    groups = {lv: sub[sub[group_col].astype(str) == lv][outcome] for lv in levels}
    if len(levels) < 2:
        # 单组/空数据：无组间可比性，返回 n/a 而非让 scipy 对退化表给出 p=1.0
        # （"p=1.0 不显著" 会被误读为两组无差异，真实含义是无法比较）。
        if kind == "continuous":
            group_stats = {
                lv: _summarise(_to_numeric(g).dropna(), normal=False) for lv, g in groups.items()
            }
        else:
            group_stats = {}
            for lv, g in groups.items():
                c = _binary_codes(g).dropna()
                group_stats[lv] = {
                    "n": len(c),
                    "events": int(c.sum()),
                    "rate": float(c.mean()) if len(c) else None,
                }
        return OutcomeResult(
            column=outcome,
            kind=kind,
            primary=primary,
            n_used=len(sub),
            group_stats=group_stats,
            test="—",
            statistic=None,
            p_value=None,
            p_adjusted=None,
            correction="",
            effect=_na_effect("OR" if kind == "binary" else "Cohen's d"),
            adjusted=None,
            adjusted_note="有效组数不足 2，无法进行组间比较",
        )
    if kind == "continuous":
        vals = {lv: _to_numeric(g).dropna() for lv, g in groups.items()}
        normal = _normal(pd.concat(vals.values()))
        arrs = [v.to_numpy(dtype=float) for v in vals.values()]
        if len(arrs) >= 2:
            test, stat, p = _test_continuous(arrs[0], arrs[1], arrs, normal)
        else:
            test, stat, p = "—", None, None
        eff = (
            _effect_continuous(arrs[0], arrs[1], normal)
            if len(arrs) == 2
            else {
                "measure": "η²",
                "value": None,
                "ci_lower": None,
                "ci_upper": None,
                "label": "n/a",
            }
        )
        group_stats = {lv: _summarise(vals[lv], normal) for lv in levels}
    else:
        codes = {lv: _binary_codes(groups[lv]) for lv in levels}
        # 编码后全空（如 3 水平有序分类被误标 binary）：不伪造 OR/p
        if not any(c.notna().any() for c in codes.values()):
            raise ValueError(f"结局 {outcome} 不是可识别的二分类变量（是/否、有/无、0/1）")
        test, stat, p = _test_binary_groups(codes)
        eff = (
            _effect_binary(codes[levels[0]], codes[levels[1]], levels[0], levels[1])
            if len(levels) == 2
            else {
                "measure": "OR",
                "value": None,
                "ci_lower": None,
                "ci_upper": None,
                "label": "n/a",
            }
        )
        group_stats = {}
        for lv in levels:
            c = codes[lv].dropna()
            group_stats[lv] = {
                "n": len(c),
                "events": int(c.sum()),
                "rate": float(c.mean()) if len(c) else None,
            }
    # 结局在所有组内均无变异（连续：全体同值；二分类：各组事件率全 0 或全 1）：
    # 检验退化（Mann-Whitney 全并列 p=1.0、Welch nan）且效应量恒为 0/1，
    # 报出"p=1.00, r=0.00" 会被读作"两组无差异"，真实含义是"无信息"。统一返回 n/a。
    if kind == "continuous":
        pooled = pd.concat([_to_numeric(g) for g in groups.values()]).dropna()
        degenerate = len(pooled) == 0 or float(pooled.nunique()) <= 1
    else:
        rates = [gs["rate"] for gs in group_stats.values() if gs["rate"] is not None]
        degenerate = len(rates) < 2 or len(set(rates)) == 1
    if degenerate:
        return OutcomeResult(
            column=outcome,
            kind=kind,
            primary=primary,
            n_used=len(sub),
            group_stats=group_stats,
            test="—",
            statistic=None,
            p_value=None,
            p_adjusted=None,
            correction="",
            effect={**eff, "value": None, "ci_lower": None, "ci_upper": None, "label": "n/a"},
            adjusted=None,
            adjusted_note="结局在各组内无变异，检验与效应量无意义",
        )
    adjusted, note = _adjusted_effect(df, group_col, outcome, kind, confounders, levels)
    return OutcomeResult(
        column=outcome,
        kind=kind,
        primary=primary,
        n_used=len(sub),
        group_stats=group_stats,
        test=test,
        statistic=stat,
        p_value=p,
        p_adjusted=None,
        correction="",
        effect=eff,
        adjusted=adjusted,
        adjusted_note=note,
    )


def _adjusted_effect(
    df: pd.DataFrame,
    group_col: str,
    outcome: str,
    kind: str,
    confounders: list[str],
    levels: list[str],
) -> tuple[dict[str, Any] | None, str | None]:
    """OLS/logistic: outcome ~ group + confounders。返回 (结果, 说明)。"""
    if len(levels) != 2:
        return None, "多组（>2）设计暂不支持调整回归，仅报告未调整效应"
    conf = [c for c in confounders if c in df.columns and c not in (group_col, outcome)]
    conf = conf[:MAX_BASELINE_CONFOUNDERS]
    if not conf:
        return None, "无可用协变量，未做调整分析"
    cols = [group_col, outcome, *conf]
    sub = df[cols].dropna().copy()
    if len(sub) < MIN_BASELINE_N:
        return None, f"完整病例不足（n={len(sub)}<{MIN_BASELINE_N}），未做调整分析"

    # 构造设计矩阵：分组 → 0/1；混杂 → dummy（分类）/ 原值（连续）
    g = (sub[group_col].astype(str) == levels[1]).astype(float)  # levels[1] 为"暴露"组
    y = _to_numeric(sub[outcome]) if kind == "continuous" else _binary_codes(sub[outcome])
    data = pd.DataFrame({"__y": y.astype(float), "__g": g})
    for i, c in enumerate(conf):
        s = sub[c]
        if _is_numeric_var(s):
            data[f"c{i}"] = _to_numeric(s)
        else:
            dummies = pd.get_dummies(s.astype(str), prefix=f"c{i}", drop_first=True, dtype=float)
            data = pd.concat([data, dummies], axis=1)
    data = data.dropna()
    # 事件数检查（二分类）
    if kind == "binary":
        events = int(data["__y"].sum())
        n_vars = data.shape[1] - 1
        if events < EPV_MIN * (n_vars + 1) or (len(data) - events) < EPV_MIN * (n_vars + 1):
            return None, (
                f"事件数不足（EPV={events / max(n_vars + 1, 1):.1f}<{EPV_MIN}），"
                "多因素调整不稳定，仅报告未调整效应"
            )
    try:
        # 用 numpy 设计矩阵而非 formula API：dummy 列名含中文/括号会让 formula 解析失败
        import statsmodels.api as sm

        x_cols = [c for c in data.columns if c.startswith("c")]
        X = sm.add_constant(data[["__g", *x_cols]].to_numpy(dtype=float), has_constant="add")
        yv = data["__y"].to_numpy(dtype=float)
        model = (
            sm.OLS(yv, X).fit()
            if kind == "continuous"
            else sm.Logit(yv, X).fit(disp=0, maxiter=200)
        )
        coef = float(model.params[1])  # [const, __g, ...]
        se = float(model.bse[1])
        p = float(model.pvalues[1])
        if kind == "binary":
            effect, lo, hi, measure = (
                float(np.exp(coef)),
                float(np.exp(coef - 1.96 * se)),
                float(np.exp(coef + 1.96 * se)),
                "aOR",
            )
        else:
            effect, lo, hi, measure = coef, coef - 1.96 * se, coef + 1.96 * se, "调整后 β"
    except Exception as exc:  # 完全分离/奇异性等
        return None, f"调整模型拟合失败（{type(exc).__name__}），仅报告未调整效应"
    return {
        "measure": measure,
        "effect": effect,
        "ci_lower": lo,
        "ci_upper": hi,
        "p_value": p,
        "confounders": conf,
        "n_used": len(data),
        "label": f"{measure}={effect:.2f} ({lo:.2f}–{hi:.2f}), p={_fmt_p(p)}",
    }, None


# ---------- 亚组 ----------


def subgroup_analysis(
    df: pd.DataFrame, group_col: str, outcome: str, kind: str, subgroup_var: str
) -> dict[str, Any]:
    """按 subgroup_var 分层，在各层内重复组间比较；交互 p 来自 group×subgroup 项。"""
    if subgroup_var not in df.columns:
        return {"variable": subgroup_var, "levels": [], "interaction_p": None}
    sub = df[[group_col, outcome, subgroup_var]].dropna()
    levels = sorted({str(v) for v in sub[subgroup_var].unique()})
    if len(levels) > 6:
        # 连续协变量按中位数二分
        med = _to_numeric(sub[subgroup_var]).median()
        sub = sub.assign(__bin=np.where(_to_numeric(sub[subgroup_var]) > med, "高", "低"))
        levels, strat_col = ["低", "高"], "__bin"
    else:
        strat_col = subgroup_var
    rows = []
    for lv in levels:
        s = (
            sub[sub[strat_col].astype(str) == lv]
            if strat_col == subgroup_var
            else sub[sub[strat_col] == lv]
        )
        if len(s) < 20:
            rows.append({"level": lv, "n": len(s), "effect": None, "note": "样本不足"})
            continue
        r = analyse_outcome(s, group_col, outcome, kind, [], primary=False)
        rows.append(
            {
                "level": lv,
                "n": len(s),
                "effect": r.effect.get("value"),
                "ci_lower": r.effect.get("ci_lower"),
                "ci_upper": r.effect.get("ci_upper"),
                "p_value": r.p_value,
            }
        )
    # 交互 p：outcome ~ group * subgroup（二分类用 logit）
    inter_p = None
    try:
        import statsmodels.api as sm

        d = sub.copy()
        g_levels = sorted(d[group_col].astype(str).unique())
        d["__g"] = (d[group_col].astype(str) == g_levels[1]).astype(float)
        d["__y"] = _to_numeric(d[outcome]) if kind == "continuous" else _binary_codes(d[outcome])
        # 亚组 dummy（drop_first）+ 显式交互项 g×s；避免 formula API 对中文水平名的解析问题
        s_dummies = pd.get_dummies(
            d[strat_col].astype(str), prefix="s", drop_first=True, dtype=float
        )
        d = pd.concat([d, s_dummies], axis=1)
        s_cols = list(s_dummies.columns)
        for c in s_cols:
            d[f"g_{c}"] = d["__g"] * d[c]
        d = d.dropna(subset=["__y"])
        if d["__y"].nunique() > 1 and s_cols:
            X = sm.add_constant(
                d[["__g", *s_cols, *[f"g_{c}" for c in s_cols]]].to_numpy(dtype=float)
            )
            m = (
                sm.OLS(d["__y"].to_numpy(dtype=float), X).fit()
                if kind == "continuous"
                else sm.Logit(d["__y"].to_numpy(dtype=float), X).fit(disp=0, maxiter=200)
            )
            inter_idx = [2 + len(s_cols) + i for i in range(len(s_cols))]  # 交互项在最后
            inter_ps = [float(m.pvalues[i]) for i in inter_idx if i < len(m.pvalues)]
            if inter_ps:
                inter_p = min(inter_ps)
    except Exception:
        inter_p = None
    return {"variable": subgroup_var, "levels": rows, "interaction_p": inter_p}


# ---------- 主入口 ----------


def run_group_comparison(
    df: pd.DataFrame,
    group_col: str,
    outcomes: list[dict[str, Any]],
    baseline_cols: list[str],
    *,
    subgroup_vars: list[str] | None = None,
) -> GroupComparisonResult:
    """组间比较主编排：Table 1 → 每个结局 → 多重校正 → 亚组（默认 2 个）。"""
    if group_col not in df.columns:
        raise ValueError(f"分组列 {group_col} 不在数据中")
    levels = [str(g) for g in df[group_col].dropna().unique()]
    if len(levels) < 2:
        # 分组列全缺失或只有一个水平：没有任何组间比较可做。静默产出空报告
        # 会让用户拿到"0 个结局"的成品而非明确报错（门禁 4 边界测试抓到）。
        raise ValueError(
            f"分组列 {group_col} 有效水平不足 2 个（当前 {len(levels)} 个），无法进行组间比较"
        )
    table1, smd = compute_table1(df, group_col, baseline_cols)

    results: list[OutcomeResult] = []
    warnings: list[str] = []
    for o in outcomes:
        col = o["column"]
        if col not in df.columns:
            warnings.append(f"结局列 {col} 不在数据中，已跳过")
            continue
        try:
            results.append(
                analyse_outcome(
                    df,
                    group_col,
                    col,
                    o["kind"],
                    baseline_cols,
                    primary=bool(o.get("primary", False)),
                )
            )
        except Exception as exc:
            # ValueError 带用户可读原因（如"不是可识别的二分类变量"）；其他异常只报类型
            detail = str(exc) if isinstance(exc, ValueError) and str(exc) else type(exc).__name__
            warnings.append(f"结局 {col} 分析失败（{detail}），已跳过")

    # 多重校正：主要结局 Holm，次要 BH
    prim_idx = [i for i, r in enumerate(results) if r.primary]
    sec_idx = [i for i, r in enumerate(results) if not r.primary]
    for idx, method in ((prim_idx, "holm"), (sec_idx, "bh")):
        if len(idx) >= 2:
            adj = adjust_pvalues([results[i].p_value for i in idx], method=method)
            for i, a in zip(idx, adj, strict=True):
                results[i].p_adjusted = a
                results[i].correction = method
        elif len(idx) == 1:
            results[idx[0]].p_adjusted = results[idx[0]].p_value
            results[idx[0]].correction = "none（单检验）"

    # 亚组：默认取前 2 个基线变量（标注探索性）
    sg_vars = subgroup_vars if subgroup_vars is not None else baseline_cols[:2]
    sg = []
    primary_outcomes = [r for r in results if r.primary] or results[:1]
    for sv in sg_vars:
        for r in primary_outcomes:
            entry = subgroup_analysis(df, group_col, r.column, r.kind, sv)
            entry["outcome"] = r.column  # 同一亚组变量会按结局重复，前端据此区分
            sg.append(entry)
    if sg:
        warnings.append("亚组分析为探索性，未做多重比较校正，结果仅供假设生成")

    return GroupComparisonResult(
        group_col=group_col,
        group_levels=levels,
        n_total=len(df),
        table1=table1,
        outcomes=results,
        subgroup=sg,
        smd=smd,
        warnings=warnings,
        baseline_cols=[c for c in baseline_cols if c in df.columns and c != group_col],
    )


# ---------- ChartAsset 适配（供 chart_publication 渲染） ----------


def to_chart_assets(
    result: GroupComparisonResult, df: pd.DataFrame | None = None
) -> list[dict[str, Any]]:
    """GroupComparisonResult → ChartAsset 列表，与预测任务共用同一渲染管线。

    love_plot（SMD）/ outcome_forest（调整优先）/ outcome_distribution（需 df）/
    subgroup_forest（探索性）。
    """
    assets: list[dict[str, Any]] = []
    if result.smd:
        assets.append(
            {
                "kind": "love_plot",
                "title": "基线均衡性",
                "data": {
                    "rows": result.smd,
                    "group_col": result.group_col,
                    "group_levels": result.group_levels,
                },
                "image_uri": None,
            }
        )
    # 结局森林图：连续结局（β）与二分类结局（OR，对数轴）度量不同，拆成两张图
    cont_rows: list[dict[str, Any]] = []
    bin_rows: list[dict[str, Any]] = []
    for o in result.outcomes:
        src = o.adjusted
        if src:
            eff, lo, hi, measure = src["effect"], src["ci_lower"], src["ci_upper"], src["measure"]
        else:
            eff, lo, hi = o.effect.get("value"), o.effect.get("ci_lower"), o.effect.get("ci_upper")
            measure = str(o.effect.get("measure", ""))
        if eff is None or lo is None or hi is None:
            continue
        row = {
            "column": o.column,
            "effect": eff,
            "ci_lower": lo,
            "ci_upper": hi,
            "measure": measure,
        }
        (bin_rows if o.kind == "binary" else cont_rows).append(row)
    if cont_rows:
        assets.append(
            {
                "kind": "outcome_forest",
                "title": "结局效应（连续结局）",
                "data": {
                    "rows": cont_rows,
                    "log_scale": False,
                    "x_label": "Adjusted effect (95% CI)",
                },
                "image_uri": None,
            }
        )
    if bin_rows:
        assets.append(
            {
                "kind": "outcome_forest",
                "title": "结局效应（二分类结局）",
                "data": {"rows": bin_rows, "log_scale": True, "x_label": "Odds ratio (log scale)"},
                "image_uri": None,
            }
        )
    if df is not None:
        panels = []
        for o in result.outcomes:
            if o.kind != "continuous" or o.column not in df.columns:
                continue
            sub = df[[result.group_col, o.column]].dropna()
            groups = []
            for lv in result.group_levels:
                mask = sub[result.group_col].astype(str) == lv
                vals = _to_numeric(sub.loc[mask, o.column]).dropna()
                groups.append({"label": lv, "values": vals.tolist()})
            if any(len(g["values"]) for g in groups):
                panels.append({"column": o.column, "groups": groups, "y_label": o.column})
        if panels:
            assets.append(
                {
                    "kind": "outcome_distribution",
                    "title": "结局分组分布",
                    "data": {"panels": panels, "group_levels": result.group_levels},
                    "image_uri": None,
                }
            )
    sg_rows: list[dict[str, Any]] = []
    for sg in result.subgroup:
        for lv in sg.get("levels", []):
            if lv.get("effect") is None:
                continue
            sg_rows.append(
                {
                    "variable": sg["variable"],
                    "level": lv["level"],
                    "outcome": sg.get("outcome", ""),
                    "effect": lv["effect"],
                    "ci_lower": lv.get("ci_lower"),
                    "ci_upper": lv.get("ci_upper"),
                    "interaction_p": sg.get("interaction_p"),
                }
            )
    if sg_rows:
        assets.append(
            {
                "kind": "subgroup_forest",
                "title": "亚组分析（探索性）",
                "data": {"rows": sg_rows, "log_scale": False, "x_label": "Effect (95% CI)"},
                "image_uri": None,
            }
        )
    return assets
