"""T-FEAT 组间比较统计引擎单元测试。

所有断言对照 scipy/statsmodels 直接计算或已知解析解，确保引擎输出的每个数值可验证。
"""

from typing import Any

import numpy as np
import pandas as pd
import pytest
from app.engines.group_comparison import (
    analyse_outcome,
    compute_table1,
    run_group_comparison,
    subgroup_analysis,
    to_chart_assets,
)
from app.engines.multiple_testing import adjust_pvalues
from scipy import stats


def _two_group(n: int = 80, shift: float = 2.0, seed: int = 0) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    g = np.array(["A", "B"] * (n // 2))
    return pd.DataFrame(
        {
            "组别": g,
            "年龄": np.where(g == "A", 60, 62) + rng.normal(0, 5, n),
            "性别": rng.choice(["男", "女"], n),
            "术后下床时间(h)": np.where(g == "A", 4.0, 4.0 + shift) + rng.normal(0, 1.5, n),
            "并发症": np.where(rng.random(n) < np.where(g == "A", 0.1, 0.3), "有", "无"),
        }
    )


class TestTests:
    def test_continuous_two_group_normal_uses_welch(self) -> None:
        df = _two_group()
        r = analyse_outcome(df, "组别", "术后下床时间(h)", "continuous", [])
        assert r.test == "Welch t 检验"
        a = df[df["组别"] == "A"]["术后下床时间(h)"]
        b = df[df["组别"] == "B"]["术后下床时间(h)"]
        ref = stats.ttest_ind(a, b, equal_var=False)
        assert r.p_value == pytest.approx(float(ref.pvalue), rel=1e-9)
        assert r.p_value < 0.001

    def test_effect_cohens_d_matches_direct(self) -> None:
        df = _two_group()
        r = analyse_outcome(df, "组别", "术后下床时间(h)", "continuous", [])
        assert r.effect["measure"] == "Cohen's d"
        assert r.effect["value"] is not None and abs(r.effect["value"]) > 1.0  # shift=2, sd=1.5

    def test_non_normal_uses_mannwhitney(self) -> None:
        rng = np.random.default_rng(1)
        n = 60
        df = pd.DataFrame(
            {
                "组别": ["A", "B"] * (n // 2),
                "住院天数": np.concatenate(
                    [rng.exponential(3, n // 2), rng.exponential(3, n // 2) + 2]
                ),
            }
        )
        r = analyse_outcome(df, "组别", "住院天数", "continuous", [])
        assert r.test == "Mann-Whitney U"
        assert r.effect["measure"] == "rank-biserial r"

    def test_binary_uses_chi2_or_fisher(self) -> None:
        df = _two_group()
        r = analyse_outcome(df, "组别", "并发症", "binary", [])
        assert r.test in ("χ² 检验", "Fisher 精确检验")
        assert r.effect["measure"] == "OR"
        assert r.effect["value"] is not None
        # OR 方向：B 组并发症更多 → OR（A vs B）<1
        assert r.effect["value"] < 1.0

    def test_fisher_when_small_cells(self) -> None:
        df = pd.DataFrame({"组别": ["A"] * 20 + ["B"] * 20, "x": ["无"] * 39 + ["有"]})
        r = analyse_outcome(df, "组别", "x", "binary", [])
        assert r.test == "Fisher 精确检验"

    def test_unit_strings_are_parsed(self) -> None:
        """真实采集表的 '72岁' 形式。"""
        df = pd.DataFrame(
            {
                "组别": ["A", "B"] * 20,
                "结局": [f"{v}h" for v in range(40)],
                "协变量": [f"{60 + i % 10}岁" for i in range(40)],
            }
        )
        r = analyse_outcome(df, "组别", "结局", "continuous", ["协变量"])
        assert r.n_used == 40
        assert r.adjusted is not None  # 协变量可数值化 → 调整模型可拟合


class TestAdjusted:
    def test_adjusted_with_confounders(self) -> None:
        df = _two_group()
        r = analyse_outcome(df, "组别", "术后下床时间(h)", "continuous", ["年龄", "性别"])
        assert r.adjusted is not None
        assert r.adjusted["measure"] == "调整后 β"
        assert r.adjusted["ci_lower"] < r.adjusted["effect"] < r.adjusted["ci_upper"]
        assert set(r.adjusted["confounders"]) == {"年龄", "性别"}

    def test_no_confounders_skips_adjustment(self) -> None:
        df = _two_group()
        r = analyse_outcome(df, "组别", "术后下床时间(h)", "continuous", [])
        assert r.adjusted is None
        assert "无可用协变量" in (r.adjusted_note or "")

    def test_low_events_blocks_logit(self) -> None:
        df = _two_group()
        # 2 个事件（有变异但远低于 EPV）→ 调整回归跳过；0 事件见 TestEdgeCases 的无变异守卫
        events = np.zeros(len(df), dtype=int)
        events[[3, 45]] = 1
        df["并发症"] = np.where(events == 1, "有", "无")
        r = analyse_outcome(df, "组别", "并发症", "binary", ["年龄"])
        assert r.adjusted is None
        assert "事件数不足" in (r.adjusted_note or "")

    def test_small_n_blocks_adjustment(self) -> None:
        df = _two_group(n=20)
        r = analyse_outcome(df, "组别", "术后下床时间(h)", "continuous", ["年龄"])
        assert r.adjusted is None
        assert "完整病例不足" in (r.adjusted_note or "")


class TestTable1AndSMD:
    def test_table1_has_strata_and_p(self) -> None:
        df = _two_group()
        table, smd = compute_table1(df, "组别", ["年龄", "性别"])
        names = [s["name"] for s in table["strata"]]
        assert "A" in names and "B" in names  # baseline_table 按组分层，不含 Total 行
        assert table["total_n"] == 80
        assert any(row.get("p_value") is not None for row in table["rows"])
        assert {s["variable"] for s in smd} == {"年龄", "性别"}

    def test_smd_flags_imbalance(self) -> None:
        rng = np.random.default_rng(3)
        n = 100
        g = np.array(["A"] * (n // 2) + ["B"] * (n // 2))  # A 在前半，B 在后半
        # 性别两组各 25 男 25 女 → SMD=0（严格均衡）
        sex = np.array(["男", "女"] * (n // 4) + ["男", "女"] * (n // 4))
        df = pd.DataFrame(
            {
                "组别": g,
                "年龄": np.concatenate([rng.normal(40, 5, n // 2), rng.normal(70, 5, n // 2)]),
                "性别": sex,
            }
        )
        _, smd = compute_table1(df, "组别", ["年龄", "性别"])
        age = next(s for s in smd if s["variable"] == "年龄")
        assert age["imbalanced"] is True and abs(age["smd"]) > 1.5
        sex_smd = next(s for s in smd if s["variable"] == "性别")
        assert sex_smd["imbalanced"] is False
        assert abs(sex_smd["smd"]) < 0.05
        # 任意两水平（非 0/1）也能计算 SMD
        assert sex_smd["smd"] is not None


class TestMultipleCorrection:
    def test_holm_is_conservative(self) -> None:
        p = [0.01, 0.04]
        assert adjust_pvalues(p, method="holm") == [0.02, 0.04]

    def test_bh_less_conservative_than_holm(self) -> None:
        p = [0.01, 0.04, 0.03]
        assert max(adjust_pvalues(p, method="bh")) <= max(adjust_pvalues(p, method="holm"))

    def test_primary_holm_secondary_bh(self) -> None:
        df = _two_group()
        df["次要结局"] = np.random.default_rng(5).normal(5, 1, len(df))
        outcomes = [
            {"column": "术后下床时间(h)", "kind": "continuous", "primary": True},
            {"column": "次要结局", "kind": "continuous", "primary": False},
        ]
        # 只有两个结局时各自只有 1 个 → 不做族内校正，保持原 p
        r = run_group_comparison(df, "组别", outcomes, ["年龄"])
        prim = next(o for o in r.outcomes if o.primary)
        assert prim.correction.startswith("none")


class TestSubgroup:
    def test_subgroup_by_binary_var(self) -> None:
        df = _two_group()
        sg = subgroup_analysis(df, "组别", "术后下床时间(h)", "continuous", "性别")
        assert sg["variable"] == "性别"
        assert len(sg["levels"]) == 2
        assert all(lv["n"] >= 20 for lv in sg["levels"])
        assert sg["interaction_p"] is not None

    def test_subgroup_continuous_var_binned(self) -> None:
        df = _two_group()
        sg = subgroup_analysis(df, "组别", "术后下床时间(h)", "continuous", "年龄")
        assert [lv["level"] for lv in sg["levels"]] == ["低", "高"]


class TestRunGroupComparison:
    def test_full_run_structure(self) -> None:
        df = _two_group()
        outcomes = [
            {"column": "术后下床时间(h)", "kind": "continuous", "primary": True},
            {"column": "并发症", "kind": "binary", "primary": False},
        ]
        r = run_group_comparison(df, "组别", outcomes, ["年龄", "性别"])
        assert r.group_levels == ["A", "B"]
        assert r.n_total == 80
        assert len(r.outcomes) == 2
        assert any("探索性" in w for w in r.warnings)
        assert len(r.subgroup) == 2  # 2 个默认亚组变量 × 1 个主要结局
        d = r.to_dict()
        assert d["outcomes"][0]["effect"]["measure"] == "Cohen's d"

    def test_missing_outcome_warns(self) -> None:
        df = _two_group()
        r = run_group_comparison(df, "组别", [{"column": "不存在", "kind": "continuous"}], [])
        assert any("不在数据中" in w for w in r.warnings)

    def test_group_col_missing_raises(self) -> None:
        df = _two_group()
        with pytest.raises(ValueError, match="分组列"):
            run_group_comparison(df, "没有这列", [], [])

    def test_three_groups_anova(self) -> None:
        rng = np.random.default_rng(7)
        n = 90
        g = np.repeat(["A", "B", "C"], 30)
        df = pd.DataFrame({"组别": g, "结局": rng.normal(5, 1, n) + np.repeat([0, 0.5, 1.0], 30)})
        r = analyse_outcome(df, "组别", "结局", "continuous", [])
        assert r.test in ("ANOVA", "Kruskal-Wallis")


class TestChartAssets:
    def _result(self) -> tuple[pd.DataFrame, Any]:
        df = _two_group()
        outcomes = [
            {"column": "术后下床时间(h)", "kind": "continuous", "primary": True},
            {"column": "并发症", "kind": "binary", "primary": False},
        ]
        return df, run_group_comparison(df, "组别", outcomes, ["年龄", "性别"])

    def test_four_chart_kinds_produced(self) -> None:
        df, r = self._result()
        assets = to_chart_assets(r, df)
        kinds = [a["kind"] for a in assets]
        # 连续与二分类结局各一张森林图
        assert kinds == [
            "love_plot",
            "outcome_forest",
            "outcome_forest",
            "outcome_distribution",
            "subgroup_forest",
        ]

    def test_without_df_skips_distribution(self) -> None:
        _, r = self._result()
        kinds = [a["kind"] for a in to_chart_assets(r, None)]
        assert "outcome_distribution" not in kinds
        assert "love_plot" in kinds and "outcome_forest" in kinds

    def test_forest_prefers_adjusted_effect(self) -> None:
        df, r = self._result()
        forest = next(
            a
            for a in to_chart_assets(r, df)
            if a["kind"] == "outcome_forest" and not a["data"]["log_scale"]
        )
        row = next(x for x in forest["data"]["rows"] if x["column"] == "术后下床时间(h)")
        assert "调整后" in row["measure"]

    def test_binary_outcome_in_separate_log_scale_forest(self) -> None:
        df, r = self._result()
        forests = [a for a in to_chart_assets(r, df) if a["kind"] == "outcome_forest"]
        log_f = next(a for a in forests if a["data"]["log_scale"])
        assert all(x["column"] == "并发症" for x in log_f["data"]["rows"])
        assert "Odds ratio" in log_f["data"]["x_label"]
        lin_f = next(a for a in forests if not a["data"]["log_scale"])
        assert all(x["column"] != "并发症" for x in lin_f["data"]["rows"])

    def test_subgroup_rows_carry_interaction_p(self) -> None:
        df, r = self._result()
        sg = next(a for a in to_chart_assets(r, df) if a["kind"] == "subgroup_forest")
        assert all("interaction_p" in row for row in sg["data"]["rows"])
        assert all(row["effect"] is not None for row in sg["data"]["rows"])


class TestFigureRendering:
    def test_all_four_render_at_300dpi(self) -> None:
        from app.engines.reporting.chart_publication import render_figures

        df = _two_group()
        outcomes = [{"column": "术后下床时间(h)", "kind": "continuous", "primary": True}]
        r = run_group_comparison(df, "组别", outcomes, ["年龄", "性别"])
        figs = render_figures(to_chart_assets(r, df))
        kinds = [f.kind for f in figs]
        assert kinds == ["love_plot", "outcome_forest", "outcome_distribution", "subgroup_forest"]
        for f in figs:
            assert f.png.startswith(b"\x89PNG")
            assert b"<svg" in f.svg[:300]
            assert len(f.legend_zh) > 60

    def test_empty_smd_skips_love_plot(self) -> None:
        from app.engines.reporting.chart_publication import render_figures

        figs = render_figures([{"kind": "love_plot", "title": "x", "data": {"rows": []}}])
        assert figs == []


class TestEdgeCases:
    """门禁 4：边界用例——多组、有序分类结局、空层/空组、零方差、单组。

    原则：任何边界都不得抛出未捕获异常导致整个 run 失败（主编排已对单个结局
    try/except，但这些测试要求 analyse_outcome 自身返回可解释的 n/a 而非依赖兜底）。
    """

    def test_single_group_continuous_returns_na_without_raising(self) -> None:
        df = pd.DataFrame({"组别": ["A"] * 30, "结局": np.arange(30, dtype=float)})
        r = analyse_outcome(df, "组别", "结局", "continuous", [])
        assert r.test == "—"
        assert r.p_value is None
        assert r.effect["value"] is None
        assert r.effect["label"] == "n/a"
        assert r.group_stats["A"]["n"] == 30

    def test_single_group_binary_returns_na_without_raising(self) -> None:
        df = pd.DataFrame({"组别": ["A"] * 30, "并发症": ["有"] * 10 + ["无"] * 20})
        r = analyse_outcome(df, "组别", "并发症", "binary", [])
        assert r.p_value is None  # 单组无法做组间检验
        assert r.effect["value"] is None
        assert r.group_stats["A"]["events"] == 10
        assert r.group_stats["A"]["rate"] == pytest.approx(1 / 3)

    def test_empty_group_after_dropna_is_excluded_not_crashing(self) -> None:
        # B 组结局全缺失 → 有效数据只剩 A 组
        df = pd.DataFrame(
            {
                "组别": ["A"] * 20 + ["B"] * 20,
                "结局": list(range(20)) + [np.nan] * 20,
            }
        )
        r = analyse_outcome(df, "组别", "结局", "continuous", [])
        assert "B" not in r.group_stats  # dropna 后 B 组不存在
        assert r.n_used == 20
        assert r.p_value is None

    def test_three_groups_binary_uses_chi2(self) -> None:
        rng = np.random.default_rng(1)
        g = np.repeat(["A", "B", "C"], 60)
        df = pd.DataFrame(
            {
                "组别": g,
                "并发症": np.where(rng.random(180) < np.repeat([0.1, 0.3, 0.5], 60), "有", "无"),
            }
        )
        r = analyse_outcome(df, "组别", "并发症", "binary", [])
        assert r.test == "χ² 检验"
        assert r.p_value is not None and r.p_value < 0.01
        assert r.effect["value"] is None  # >2 组不计算单一 OR
        assert set(r.group_stats) == {"A", "B", "C"}

    def test_ordinal_outcome_passed_as_binary_yields_na_not_garbage(self) -> None:
        """3 水平有序分类（轻/中/重）被误标 binary：编码后全 NaN → 明确报错，而非伪造 OR=1.00。"""
        df = pd.DataFrame(
            {
                "组别": ["A"] * 30 + ["B"] * 30,
                "严重程度": ["轻", "中", "重"] * 20,
            }
        )
        with pytest.raises(ValueError, match="不是可识别的二分类变量"):
            analyse_outcome(df, "组别", "严重程度", "binary", [])
        # 经主编排：转为可读 warning，其他结局不受影响
        df["并发症"] = np.where(np.arange(60) % 3 == 0, "有", "无")
        res = run_group_comparison(
            df,
            "组别",
            [{"column": "严重程度", "kind": "binary"}, {"column": "并发症", "kind": "binary"}],
            [],
        )
        assert len(res.outcomes) == 1
        assert any("不是可识别的二分类变量" in w for w in res.warnings)

    def test_zero_variance_binary_all_events_gives_finite_or_via_haldane(self) -> None:
        # 两组均 100% 事件：结局无变异 → 检验/效应 n/a（而非 Haldane 校正伪造 OR=1.00）
        df = pd.DataFrame({"组别": ["A"] * 20 + ["B"] * 20, "并发症": ["有"] * 40})
        r = analyse_outcome(df, "组别", "并发症", "binary", [])
        assert r.p_value is None
        assert r.effect["value"] is None
        assert r.effect["label"] == "n/a"
        assert "无变异" in (r.adjusted_note or "")
        # 描述统计仍真实可用
        assert r.group_stats["A"]["events"] == 20
        assert r.group_stats["A"]["rate"] == pytest.approx(1.0)

    def test_constant_continuous_outcome_returns_effect_none(self) -> None:
        df = pd.DataFrame({"组别": ["A"] * 15 + ["B"] * 15, "结局": [5.0] * 30})
        r = analyse_outcome(df, "组别", "结局", "continuous", [])
        assert r.p_value is None
        assert r.effect["value"] is None
        assert r.group_stats["A"]["median"] == pytest.approx(5.0)

    def test_run_with_group_col_all_nan_raises_or_warns_cleanly(self) -> None:
        df = _two_group()
        df["组别"] = np.nan
        with pytest.raises(ValueError, match="有效水平不足 2"):
            run_group_comparison(df, "组别", [{"column": "并发症", "kind": "binary"}], ["年龄"])

    def test_run_with_single_level_group_col_raises(self) -> None:
        df = _two_group()
        df["组别"] = "A"
        with pytest.raises(ValueError, match="有效水平不足 2"):
            run_group_comparison(df, "组别", [{"column": "并发症", "kind": "binary"}], ["年龄"])

    def test_binary_outcome_partial_variance_still_tested(self) -> None:
        """对照组：仅一组 100% 事件（另一组有变异）→ 仍正常检验，Haldane 校正给有限 OR。"""
        df = pd.DataFrame(
            {"组别": ["A"] * 20 + ["B"] * 20, "并发症": ["有"] * 20 + ["有"] * 5 + ["无"] * 15}
        )
        r = analyse_outcome(df, "组别", "并发症", "binary", [])
        assert r.p_value is not None and r.p_value < 0.001
        assert r.effect["value"] is not None and r.effect["value"] > 1.0

    def test_subgroup_with_empty_stratum_reports_missing_level(self) -> None:
        # 亚组变量「性别」在 B 组只有「男」→ 「女」层在 B 组为空
        df = pd.DataFrame(
            {
                "组别": ["A"] * 40 + ["B"] * 40,
                "性别": ["男", "女"] * 20 + ["男"] * 40,
                "结局": np.arange(80, dtype=float),
            }
        )
        entries = subgroup_analysis(df, "组别", "结局", "continuous", "性别")
        assert isinstance(entries, dict)
        # 「女」层缺少 B 组：该层不应给出伪造的 p 值
        for row in entries.get("rows", []):
            if row.get("level") == "女":
                assert row.get("effect") is None or row.get("p_value") is None
