"""T-FEAT 组间比较：研究设计识别引擎单元测试。

覆盖：survival 路由、group_comparison 路由与角色分配、prediction 回退、
unknown 回退、术前/术后区分、分组样本量告警、标识符排除。
"""

import numpy as np
import pandas as pd
import pytest
from app.engines.study_design import MAX_OUTCOMES, design_from_dataframe, detect_study_design


def _cas_like(n: int = 120, seed: int = 0) -> pd.DataFrame:
    """模拟真实 CAS 采集表布局：分组列 + 基线 + 术前/术后指标 + 日期/序号。"""
    rng = np.random.default_rng(seed)
    group = rng.choice(["TRA", "TFA"], n)
    return pd.DataFrame(
        {
            "序号": np.arange(1, n + 1),
            "入院日期": pd.date_range("2026-01-01", periods=n).strftime("%Y-%m-%d"),
            "入组分组(TRA/TFA)": group,
            "性别": rng.choice(["男", "女"], n),
            "年龄": rng.normal(65, 10, n).round(0),
            "BMI(kg/m²)": rng.normal(24, 3, n).round(1),
            "高血压": rng.choice(["是", "否"], n),
            "既往脑卒中史": rng.choice(["是", "否"], n),
            "术前Barthel指数": rng.choice([80, 90, 100], n),
            "术后首次下床时间(h)": np.where(group == "TRA", 3.0, 5.0) + rng.normal(0, 1, n),
            "术后住院天数(d)": np.where(group == "TRA", 3.0, 4.5) + rng.normal(0, 0.8, n),
            "总住院天数(d)": np.where(group == "TRA", 6.0, 8.0) + rng.normal(0, 1.2, n),
            "出院时Barthel指数": rng.choice([85, 90, 95, 100], n),
            "术中并发症(有/无，注明)": rng.choice(["无", "有"], n, p=[0.95, 0.05]),
        }
    )


class TestRouting:
    def test_cas_layout_is_group_comparison(self) -> None:
        d = design_from_dataframe(_cas_like())
        assert d.design == "group_comparison"
        assert d.group_col == "入组分组(TRA/TFA)"
        assert sorted(d.group_levels) == ["TFA", "TRA"]
        assert d.confidence >= 0.8

    def test_outcomes_primary_first_and_baseline_excluded(self) -> None:
        d = design_from_dataframe(_cas_like())
        cols = [o["column"] for o in d.outcomes]
        assert cols[0] == "术后首次下床时间(h)"  # 主要结局（命中「首次」）排首位
        assert "术前Barthel指数" not in cols  # 术前是基线，不是结局
        assert "术前Barthel指数" in d.baseline_cols
        assert "出院时Barthel指数" in cols
        kinds = {o["column"]: o["kind"] for o in d.outcomes}
        assert kinds["术中并发症(有/无，注明)"] == "binary"
        assert kinds["术后住院天数(d)"] == "continuous"

    def test_dates_and_ids_excluded(self) -> None:
        d = design_from_dataframe(_cas_like())
        assert "序号" in d.excluded_cols
        assert "入院日期" in d.excluded_cols
        assert "序号" not in d.baseline_cols and "入院日期" not in d.baseline_cols

    def test_baseline_cols_do_not_include_group_or_outcomes(self) -> None:
        d = design_from_dataframe(_cas_like())
        assert d.group_col not in d.baseline_cols
        assert not any(o["column"] in d.baseline_cols for o in d.outcomes)
        assert "既往脑卒中史" in d.baseline_cols  # 病史是协变量

    def test_survival_when_followup_and_event(self) -> None:
        rng = np.random.default_rng(1)
        n = 80
        df = pd.DataFrame(
            {
                "os_months": rng.exponential(12, n).round(1),
                "death": rng.binomial(1, 0.4, n),
                "group": rng.choice(["A", "B"], n),
                "术后住院天数(d)": rng.normal(5, 1, n),
            }
        )
        d = design_from_dataframe(df)
        assert d.design == "survival"
        assert d.time_col == "os_months" and d.event_col == "death"

    def test_prediction_when_label_but_no_group(self) -> None:
        rng = np.random.default_rng(2)
        n = 100
        df = pd.DataFrame(
            {
                "age": rng.normal(60, 8, n),
                "crp": rng.lognormal(2, 1, n),
                "readmission_30d": rng.binomial(1, 0.2, n),
            }
        )
        d = design_from_dataframe(df)
        assert d.design == "prediction"
        assert d.label_col == "readmission_30d"
        assert d.task_type == "classification"

    def test_unknown_when_nothing_recognised(self) -> None:
        df = pd.DataFrame({"foo": [1, 2, 3], "bar": ["x", "y", "x"]})
        d = design_from_dataframe(df)
        assert d.design == "unknown"
        assert d.confidence == 0.0


class TestGroupRules:
    def test_group_needs_outcome_otherwise_prediction(self) -> None:
        # 有 group 列但没有任何结局指标列 → 退回 prediction（用 Label 列）或 unknown
        df = pd.DataFrame({"group": ["A", "B"] * 20, "readmission_30d": [0, 1] * 20})
        d = design_from_dataframe(df)
        assert d.design == "prediction"
        assert d.group_col is None

    def test_small_group_emits_warning(self) -> None:
        df = _cas_like(60)
        df.loc[df.index[-5:], "入组分组(TRA/TFA)"] = "TFA"
        df.loc[df.index[:-5], "入组分组(TRA/TFA)"] = "TRA"
        d = design_from_dataframe(df)
        assert any("<10" in w or "样本" in w for w in d.warnings)

    def test_group_with_four_levels_is_not_group(self) -> None:
        df = _cas_like()
        df["入组分组(TRA/TFA)"] = np.resize(["A", "B", "C", "D"], len(df))
        d = design_from_dataframe(df)
        assert d.design != "group_comparison"

    def test_outcomes_capped(self) -> None:
        df = _cas_like()
        for i in range(10):
            df[f"术后指标{i}时间(h)"] = np.random.default_rng(i).normal(5, 1, len(df))
        d = design_from_dataframe(df)
        assert len(d.outcomes) == MAX_OUTCOMES


class TestProfileInput:
    def test_profile_only_without_df(self) -> None:
        profile = [
            {"name": "序号", "inferred_type": "id", "semantic": None, "unique": 100, "n_rows": 100},
            {
                "name": "组别",
                "inferred_type": "categorical",
                "semantic": "Group",
                "unique": 2,
                "n_rows": 100,
            },
            {
                "name": "术后下床时间(h)",
                "inferred_type": "continuous",
                "semantic": None,
                "unique": 30,
                "n_rows": 100,
            },
            {
                "name": "年龄",
                "inferred_type": "continuous",
                "semantic": "Age",
                "unique": 40,
                "n_rows": 100,
            },
        ]
        d = detect_study_design(profile)
        assert d.design == "group_comparison"
        assert d.group_col == "组别"
        assert d.group_levels == []  # 无 df 时无法枚举水平
        assert d.outcomes[0]["column"] == "术后下床时间(h)"


@pytest.mark.parametrize("bad", [[], [{"name": "", "inferred_type": "continuous"}]])
def test_degenerate_profile_does_not_crash(bad: list[dict]) -> None:
    d = detect_study_design(bad)
    assert d.design in ("unknown", "prediction")
