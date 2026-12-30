"""T-FIX 单元测试：退化分类器守门（全预测阴性模型不得被推荐）。

回归背景：11% 阳性率数据上，logreg 在阈值 0.5 下敏感度=0、精确率=0，
但 AUC>0.5、准确率高，旧实现仍将其评为"最佳"。
"""

from app.engines.comparison.ranking import (
    build_recommendation,
    is_degenerate_classifier,
    rank_models,
)


def _metrics(auc: float, recall: float, precision: float, brier: float = 0.1) -> dict:
    return {
        "auc": {"mean": auc, "std": 0.05},
        "recall": {"mean": recall, "std": 0.0},
        "precision": {"mean": precision, "std": 0.0},
        "brier": {"mean": brier, "std": 0.01},
    }


def test_is_degenerate_classifier_positive() -> None:
    assert is_degenerate_classifier(_metrics(0.6, 0.0, 0.0))


def test_is_degenerate_classifier_negative_when_recall_nonzero() -> None:
    assert not is_degenerate_classifier(_metrics(0.6, 0.02, 0.1))


def test_is_degenerate_classifier_negative_when_missing_metrics() -> None:
    assert not is_degenerate_classifier({"auc": {"mean": 0.6, "std": 0.1}})


def test_is_degenerate_classifier_accepts_sensitivity_ppv_aliases() -> None:
    m = {"sensitivity": {"mean": 0.0}, "ppv": {"mean": 0.0}}
    assert is_degenerate_classifier(m)


def test_degenerate_model_sinks_below_normal_model() -> None:
    rows = [
        {"model_key": "logreg", "metrics": _metrics(0.58, 0.0, 0.0, brier=0.10)},
        {"model_key": "rf", "metrics": _metrics(0.56, 0.02, 0.1, brier=0.11)},
    ]
    ranked = rank_models("classification", rows)
    assert ranked[0].model_key == "rf"
    assert ranked[-1].model_key == "logreg"
    assert ranked[-1].extras.get("degenerate") is True


def test_degenerate_reason_mentions_threshold_and_pr_auc() -> None:
    rows = [{"model_key": "logreg", "metrics": _metrics(0.58, 0.0, 0.0)}]
    rec = build_recommendation("classification", rows)
    reason = rec["top"][0]["reason"]
    assert "阈值" in reason
    assert "PR-AUC" in reason
    assert "主指标最高" not in reason


def test_recommendation_exposes_degenerate_models_list() -> None:
    rows = [
        {"model_key": "logreg", "metrics": _metrics(0.58, 0.0, 0.0)},
        {"model_key": "rf", "metrics": _metrics(0.56, 0.02, 0.1)},
    ]
    rec = build_recommendation("classification", rows)
    assert rec["degenerate_models"] == ["logreg"]
    degenerate_scores = [s for s in rec["scores"] if s.get("degenerate")]
    assert [s["model_key"] for s in degenerate_scores] == ["logreg"]


def test_survival_task_not_flagged() -> None:
    # 生存任务没有 recall/precision，不应被误标
    rows = [
        {
            "model_key": "coxph",
            "metrics": {"c_index": {"mean": 0.7, "std": 0.02}, "ibs": {"mean": 0.1, "std": 0.01}},
        }
    ]
    ranked = rank_models("survival", rows)
    assert ranked[0].extras == {}


def test_all_degenerate_still_ranked() -> None:
    rows = [
        {"model_key": "a", "metrics": _metrics(0.55, 0.0, 0.0)},
        {"model_key": "b", "metrics": _metrics(0.60, 0.0, 0.0)},
    ]
    ranked = rank_models("classification", rows)
    assert [m.model_key for m in ranked] == ["b", "a"]  # 得分高者仍在前
    assert all(m.extras.get("degenerate") for m in ranked)
