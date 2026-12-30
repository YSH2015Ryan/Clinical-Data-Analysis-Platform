"""T-FIX：研究设计方向性检查（因果倒置守门）。

回归背景：真实 CAS 数据中「入组分组(TRA/TFA)」被当成预测目标，用术后下床时间、
住院天数等下游变量得到 AUC 0.945 并被推荐为最佳模型，报告显示 GREEN。
TARGET_PROXY 不会触发（没有单一变量与分组完全相同），需要独立的方向性规则。
"""

import numpy as np
import pandas as pd
import pytest
from app.engines.leakage import inspect_design_direction, inspect_leakage


def _cas_inverted(n: int = 150, seed: int = 0) -> pd.DataFrame:
    """分组列 + 术后下游变量（下游变量由分组决定 → 可被反推）。"""
    rng = np.random.default_rng(seed)
    arm = rng.choice(["TRA", "TFA"], n)
    return pd.DataFrame(
        {
            "入组分组(TRA/TFA)": arm,
            "年龄": rng.normal(66, 9, n).round(0),
            "术前Barthel指数": rng.choice([80, 90, 100], n),
            "术后首次下床时间(h)": np.where(arm == "TRA", 3.5, 24.0) + rng.normal(0, 1.5, n),
            "术后住院天数(d)": np.where(arm == "TRA", 3.5, 4.5) + rng.normal(0, 1, n),
            "出院时Barthel指数": np.where(arm == "TRA", 95, 80) + rng.normal(0, 5, n),
        }
    )


class TestDetectsCausalInversion:
    def test_blocker_when_downstream_predicts_arm(self) -> None:
        df = _cas_inverted()
        insp = inspect_design_direction(
            df, target_col="入组分组(TRA/TFA)", task_type="classification"
        )
        assert insp.has_blocking_issue
        f = insp.findings[0]
        assert f.code == "CAUSAL_INVERSION"
        assert f.severity == "blocker"
        assert f.evidence["cv_auc"] >= 0.90
        assert "术后首次下床时间(h)" in f.columns
        assert "组间比较" in f.recommended_action

    def test_critical_when_moderately_separable(self) -> None:
        # 中等下游信号 → AUC 落在 0.80–0.90 → critical（触发人工门而非直接 blocker）
        rng = np.random.default_rng(1)
        n = 300
        arm = rng.choice(["A", "B"], n)
        df = pd.DataFrame(
            {
                "treatment_group": arm,
                # 均值差 2、σ=2 → 单变量 AUC≈0.76；两变量叠加落到 0.80–0.90 区间
                "术后指标": np.where(arm == "A", 5, 7) + rng.normal(0, 2, n),
                "出院评分": np.where(arm == "A", 90, 85) + rng.normal(0, 6, n),
                "x": rng.normal(0, 1, n),
            }
        )
        insp = inspect_design_direction(
            df, target_col="treatment_group", task_type="classification"
        )
        assert insp.findings, "应检测到中等程度的因果倒置"
        f = insp.findings[0]
        assert f.code == "CAUSAL_INVERSION"
        assert f.severity == "critical"
        assert 0.80 <= f.evidence["cv_auc"] < 0.90
        assert insp.has_gate_issue and not insp.has_blocking_issue

    def test_no_finding_for_true_outcome(self) -> None:
        # 真正的二分类结局（不含上游词）即使被下游变量预测也不应报因果倒置
        rng = np.random.default_rng(2)
        n = 200
        y = rng.binomial(1, 0.3, n)
        df = pd.DataFrame(
            {
                "readmission_30d": y,
                "术后并发症": np.where(y == 1, 8, 4) + rng.normal(0, 1, n),
                "age": rng.normal(60, 8, n),
            }
        )
        insp = inspect_design_direction(
            df, target_col="readmission_30d", task_type="classification"
        )
        assert not insp.findings

    def test_no_finding_without_downstream_features(self) -> None:
        df = pd.DataFrame(
            {"group": ["A", "B"] * 40, "age": np.random.default_rng(3).normal(60, 8, 80)}
        )
        insp = inspect_design_direction(df, target_col="group", task_type="classification")
        assert not insp.findings

    def test_skips_non_classification(self) -> None:
        df = _cas_inverted()
        assert not inspect_design_direction(
            df, target_col="入组分组(TRA/TFA)", task_type="regression"
        ).findings

    def test_skips_small_minority_class(self) -> None:
        df = pd.DataFrame(
            {
                "group": ["A"] * 95 + ["B"] * 5,  # 少数类 <10 → 不做 CV
                "术后指标": np.arange(100, dtype=float),
            }
        )
        assert not inspect_design_direction(
            df, target_col="group", task_type="classification"
        ).findings

    def test_missing_target_column(self) -> None:
        df = pd.DataFrame({"x": [1, 2, 3]})
        assert not inspect_design_direction(
            df, target_col="nope", task_type="classification"
        ).findings


@pytest.mark.parametrize(
    "name, expected",
    [
        ("入组分组(TRA/TFA)", True),
        ("treatment_arm", True),
        ("组别", True),
        ("干预", True),
        ("readmission_30d", False),
        ("mortality", False),
    ],
)
def test_upstream_token_detection(name: str, expected: bool) -> None:
    from app.engines.leakage import _target_looks_upstream

    assert _target_looks_upstream(name) is expected


class TestDuplicatePatientGate:
    """T-FIX：重复患者泄漏（项目自承认 Critical 债务）——随机 KFold 必须 critical。"""

    def _repeated_df(self, name: str = "病历号") -> pd.DataFrame:
        rng = np.random.default_rng(5)
        # 30 个"患者"各 3 次记录 = 90 行
        pid = np.repeat([f"P{i:03d}" for i in range(30)], 3)
        return pd.DataFrame(
            {
                name: pid,
                "age": rng.normal(60, 8, 90).round(0),
                "readmission_30d": rng.binomial(1, 0.3, 90),
            }
        )

    def test_configured_group_col_random_cv_is_critical(self) -> None:
        df = self._repeated_df()
        insp = inspect_leakage(
            df, target_col="readmission_30d", group_col="病历号", cv_strategy="kfold"
        )
        f = next(x for x in insp.findings if x.code == "DUPLICATE_PATIENT")
        assert f.severity == "critical"
        assert insp.has_gate_issue

    def test_group_aware_cv_downgrades_to_warning(self) -> None:
        df = self._repeated_df()
        insp = inspect_leakage(
            df, target_col="readmission_30d", group_col="病历号", cv_strategy="group_kfold"
        )
        f = next(x for x in insp.findings if x.code == "DUPLICATE_PATIENT")
        assert f.severity == "warning"
        assert not insp.has_gate_issue

    def test_unconfigured_id_like_column_is_critical(self) -> None:
        df = self._repeated_df()
        insp = inspect_leakage(df, target_col="readmission_30d", cv_strategy="kfold")
        f = next(x for x in insp.findings if x.code == "PATIENT_ID_NOT_CONFIGURED")
        assert f.severity == "critical"
        assert f.columns[0] == "病历号"
        assert insp.has_gate_issue

    def test_english_id_column_detected(self) -> None:
        df = self._repeated_df("patient_id")
        insp = inspect_leakage(df, target_col="readmission_30d", cv_strategy="kfold")
        assert any(x.code == "PATIENT_ID_NOT_CONFIGURED" for x in insp.findings)

    def test_unique_column_not_flagged(self) -> None:
        df = pd.DataFrame(
            {"序号": range(100), "readmission_30d": np.random.default_rng(6).binomial(1, 0.3, 100)}
        )
        insp = inspect_leakage(df, target_col="readmission_30d", cv_strategy="kfold")
        assert not any(x.code == "PATIENT_ID_NOT_CONFIGURED" for x in insp.findings)
