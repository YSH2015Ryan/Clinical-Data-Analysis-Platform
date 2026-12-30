"""T-FIX 单元测试：结局列词典扩展 + 平局打破规则（结局列误识别修复）。

回归背景：多个 0/1 列同为 0.5 置信度时，旧实现按列序取首个，把干预列
had_surgery 当结局，导致 AUC≈0.5 的无意义分析。
"""

import pandas as pd
from app.engines.columns import recognize_semantic
from app.engines.task_detection import Candidate, _sorted, detect_task


def _bin(n: int, p: float, seed: int = 0) -> pd.Series:
    import numpy as np

    return pd.Series(np.random.default_rng(seed).binomial(1, p, n))


# ---- 词典 ----


def test_readmission_30d_is_label_via_token_match() -> None:
    s = _bin(200, 0.12)
    sem = recognize_semantic("readmission_30d", s)
    assert sem.semantic == "Label"
    assert sem.confidence >= 0.9
    assert "readmission" in sem.reason


def test_clinical_outcome_words_are_label() -> None:
    s = _bin(200, 0.2)
    for name in ("mortality", "sepsis", "complication", "icu_admission", "reoperation"):
        assert recognize_semantic(name, s).semantic == "Label", name


def test_chinese_outcome_words_are_label() -> None:
    s = _bin(200, 0.2)
    for name in ("是否再入院", "并发症", "脓毒症"):
        assert recognize_semantic(name, s).semantic == "Label", name


def test_mortality_90d_prefix_match() -> None:
    # mortality_90d 词元切分为 {mortality, 90d}，词元匹配(0.9)优先于前缀匹配(0.85)
    s = _bin(200, 0.3)
    sem = recognize_semantic("mortality_90d", s)
    assert sem.semantic == "Label"
    assert sem.confidence >= 0.85


def test_prefix_match_hits_when_not_a_token() -> None:
    # mortality90d 无分隔符 → _tokens 得到单个词元 {mortality90d}，词元不匹配；
    # norm 以 mortality 开头且后缀 90d 以数字开头 → 前缀匹配 0.85
    s = _bin(200, 0.3)
    sem = recognize_semantic("mortality90d", s)
    assert sem.semantic == "Label"
    assert sem.confidence == 0.85
    assert "前缀" in sem.reason


def test_clinical_word_with_continuous_values_not_label() -> None:
    # mortality_rate / readmission_count 是连续变量，不应被当成结局列
    s = pd.Series([0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0, 1.1, 1.2])
    assert recognize_semantic("mortality_rate", s).semantic is None
    counts = pd.Series(range(0, 15))
    assert recognize_semantic("readmission_count", counts).semantic is None


def test_generic_label_word_keeps_old_behaviour_for_continuous() -> None:
    # 原 label/target/outcome 关键词不做取值守卫（兼容既有行为）
    s = pd.Series([0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0, 1.1, 1.2])
    assert recognize_semantic("target_score", s).semantic == "Label"


def test_recurrence_stays_event_not_label() -> None:
    s = _bin(200, 0.3)
    assert recognize_semantic("recurrence", s).semantic == "Event"


def test_had_surgery_has_no_semantic() -> None:
    s = pd.Series(["yes", "no"] * 50)
    assert recognize_semantic("had_surgery", s).semantic is None


# ---- Group 语义（T-FEAT 组间比较）----


def test_treatment_arm_column_is_group_not_label() -> None:
    # 回归：入组分组(TRA/TFA) 曾因「分组」命中 Label 被当成预测目标（AUC 0.945 的因果倒置）
    s = pd.Series(["TRA", "TFA"] * 30)
    sem = recognize_semantic("入组分组(TRA/TFA)", s)
    assert sem.semantic == "Group"
    assert recognize_semantic("group", s).semantic == "Group"
    assert recognize_semantic("treatment_arm", s).semantic == "Group"


def test_group_requires_2_to_3_levels() -> None:
    two = pd.Series(["A", "B"] * 20)
    four = pd.Series(["A", "B", "C", "D"] * 10)
    continuous = pd.Series(range(50))
    assert recognize_semantic("group", two).semantic == "Group"
    assert recognize_semantic("group", four).semantic is None  # >3 类更像多分类结局
    assert recognize_semantic("group", continuous).semantic is None


def test_history_prefix_excludes_label() -> None:
    # 「既往脑卒中史」是基线变量：卒中 子串不应使其成为结局
    s = _bin(200, 0.3)
    assert recognize_semantic("既往脑卒中史", s).semantic is None
    assert recognize_semantic("高血压病史", s).semantic is None
    assert recognize_semantic("history_of_stroke", s).semantic is None
    # 无病史前缀的同词仍是结局
    assert recognize_semantic("stroke", s).semantic == "Label"


# ---- 平局打破 ----


def test_sorted_prefers_outcome_over_intervention_at_equal_confidence() -> None:
    outcome = Candidate("readmission_30d", 0.5, "0/1 二值列", positive_rate=0.12)
    intervention = Candidate("had_surgery", 0.5, "0/1 二值列", positive_rate=0.3)
    assert _sorted([intervention, outcome])[0].column == "readmission_30d"


def test_sorted_prefers_reasonable_prevalence() -> None:
    rare = Candidate("rare_flag", 0.5, "0/1 二值列", positive_rate=0.005)
    normal = Candidate("outcome_b", 0.5, "0/1 二值列", positive_rate=0.2)
    assert _sorted([rare, normal])[0].column == "outcome_b"


def test_sorted_confidence_dominates() -> None:
    # 词典命中(0.9)即使阳性率极端也应压过泛猜(0.5)
    high = Candidate("mortality", 0.9, "词典", positive_rate=0.02)
    low = Candidate("outcome_b", 0.5, "泛猜", positive_rate=0.3)
    assert _sorted([low, high])[0].column == "mortality"


def test_sorted_is_stable_for_identical_keys() -> None:
    a = Candidate("a_col", 0.5, "x", positive_rate=0.2)
    b = Candidate("b_col", 0.5, "x", positive_rate=0.2)
    assert [c.column for c in _sorted([b, a])] == ["a_col", "b_col"]


# ---- 端到端识别 ----


def test_detect_task_prefers_outcome_over_intervention_column() -> None:
    import numpy as np

    rng = np.random.default_rng(42)
    n = 300
    df = pd.DataFrame(
        {
            "age": rng.normal(60, 10, n),
            # 干预列在 CSV 中排在结局列之前（复现原始 bug 的列序）
            "had_surgery": rng.binomial(1, 0.3, n),
            "readmission_30d": rng.binomial(1, 0.15, n),
        }
    )
    det = detect_task(df)
    assert det.recommended_task == "classification"
    top = det.candidates["label_col"][0].column
    assert top == "readmission_30d"


def test_detect_task_from_profile_uses_positive_rate() -> None:
    from app.engines.task_detection import detect_task_from_profile

    profile = [
        {
            "name": "age",
            "inferred_type": "continuous",
            "semantic": "Age",
            "unique": 200,
            "min": 30,
            "max": 90,
        },
        {
            "name": "had_surgery",
            "inferred_type": "continuous",
            "semantic": None,
            "unique": 2,
            "min": 0,
            "max": 1,
            "positive_rate": 0.3,
        },
        {
            "name": "readmission_30d",
            "inferred_type": "continuous",
            "semantic": None,
            "unique": 2,
            "min": 0,
            "max": 1,
            "positive_rate": 0.12,
        },
    ]
    det = detect_task_from_profile(profile)
    assert det.recommended_task == "classification"
    assert det.candidates["label_col"][0].column == "readmission_30d"
