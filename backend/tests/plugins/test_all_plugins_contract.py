"""T-P2-1：全部内置插件的可用性契约测试。

背景：README 承诺"内置 20+ 成熟模型"，但此前没有任何测试通过 registry 的
entry point 真正加载全部插件并走通 fit → evaluate → explain → predict_artifacts。
DeepSurv 曾因 pycox API 变更在默认安装下静默加载失败而无人发现。

本测试对 registry 加载到的每个 adapter，按其声明的 task_types 用合成数据
走 worker 实际使用的同一调用序列，断言：
- 必需指标存在且有限
- explain/predict_artifacts 不抛异常（可返回 None/{}）
- 注册表数量不低于已知的内置插件数（防止静默拒绝）
"""

from __future__ import annotations

import importlib.util
import math

import numpy as np
import pandas as pd
import pytest
from app.engines.model_registry import ModelRegistry

EXPECTED_BUILTIN_COUNT = 21  # pyproject.toml [project.entry-points."cdap.models"] 条目数


@pytest.fixture(scope="module")
def registry() -> ModelRegistry:
    r = ModelRegistry()
    r.load()
    return r


def _finite(v: object) -> bool:
    return isinstance(v, (int, float)) and math.isfinite(float(v))


def _classification_data(n: int = 160, seed: int = 0) -> tuple[pd.DataFrame, pd.Series]:
    rng = np.random.default_rng(seed)
    x1, x2 = rng.normal(size=n), rng.normal(size=n)
    y = rng.binomial(1, 1 / (1 + np.exp(-(1.2 * x1 - 0.8 * x2))))
    return pd.DataFrame({"x1": x1, "x2": x2, "x3": rng.normal(size=n)}), pd.Series(y, name="y")


def _regression_data(n: int = 160, seed: int = 1) -> tuple[pd.DataFrame, pd.Series]:
    rng = np.random.default_rng(seed)
    x1, x2 = rng.normal(size=n), rng.normal(size=n)
    y = 2.0 * x1 - 1.0 * x2 + rng.normal(scale=0.5, size=n)
    return pd.DataFrame({"x1": x1, "x2": x2, "x3": rng.normal(size=n)}), pd.Series(y, name="y")


def _survival_data(n: int = 180, seed: int = 2) -> tuple[pd.DataFrame, np.ndarray]:
    """sksurv 结构化数组 y（字段 event/time）——与 worker 传给生存适配器的格式一致。"""
    rng = np.random.default_rng(seed)
    x1, x2 = rng.normal(size=n), rng.normal(size=n)
    t = rng.exponential(10 * np.exp(0.5 * x1), n)
    e = rng.binomial(1, 0.6, n).astype(bool)
    X = pd.DataFrame({"x1": x1, "x2": x2, "x3": rng.normal(size=n)})
    y = np.empty(n, dtype=[("event", bool), ("time", float)])
    y["event"] = e
    y["time"] = t
    return X, y


def _count_data(n: int = 160, seed: int = 3) -> tuple[pd.DataFrame, pd.Series]:
    """Poisson/负二项需要非负整数计数结局。"""
    rng = np.random.default_rng(seed)
    x1, x2 = rng.normal(size=n), rng.normal(size=n)
    mu = np.exp(0.5 + 0.4 * x1 - 0.3 * x2)
    y = rng.poisson(mu)
    return pd.DataFrame({"x1": x1, "x2": x2, "x3": rng.normal(size=n)}), pd.Series(y, name="y")


def _data_for(task_type: str, adapter_key: str | None = None) -> tuple[pd.DataFrame, object]:
    if adapter_key in {"poisson", "negbin"}:
        return _count_data()
    if task_type == "classification":
        return _classification_data()
    if task_type == "regression":
        return _regression_data()
    return _survival_data()


# 每个任务类型的核心指标（docs/09 §3）；缺失即视为插件契约破坏
_CORE_METRICS = {
    "classification": {"auc"},
    "regression": {"rmse", "r2"},
    "survival": {"c_index"},
}
# 计数结局模型（Poisson/负二项）：OLS R² 不适用（学界用 McFadden 伪 R²），
# 核心指标只要求排名主指标 rmse 存在；worker 的 _SECONDARY(r2) 缺失则次级分量记 0，不影响参与排名。
_COUNT_MODELS = {"poisson", "negbin"}
# 这些指标在边界条件下按设计返回 NaN（metrics.py 注释："不虚构"），不视为失败
_NAN_OK = {"adjusted_r2", "mape", "calibration_slope", "calibration_intercept"}

# dummy 是纯基线（无区分能力，无 AUC），不参与核心指标契约；单独断言其 accuracy 存在
_EXCLUDE_FROM_CORE = {"dummy"}
# deepsurv 由专项测试覆盖（torch 可选依赖；未安装时注册表应拒绝）
_SEPARATE_TESTS = {"dummy", "deepsurv"}


def test_registry_loads_all_builtin_plugins(registry: ModelRegistry) -> None:
    keys = {r.adapter.key for r in registry.all()}
    assert len(keys) >= EXPECTED_BUILTIN_COUNT - 1, (
        f"注册表只有 {len(keys)} 个插件（预期 ≥{EXPECTED_BUILTIN_COUNT - 1}）："
        "有内置插件被静默拒绝加载"
    )
    # 核心插件必须在场
    for must in ("logreg", "rf", "xgboost", "coxph", "rsf", "lasso", "gam", "gee"):
        assert must in keys, f"核心插件 {must} 未加载"


@pytest.mark.parametrize("task_type", ["classification", "regression", "survival"])
def test_every_adapter_of_task_runs_full_lifecycle(registry: ModelRegistry, task_type: str) -> None:
    adapters = registry.for_task(task_type)
    assert adapters, f"{task_type} 没有任何可用插件"
    failures: list[str] = []
    for adapter in adapters:
        key = adapter.key
        if key == "deepsurv":
            continue  # 专项测试覆盖
        X, y = _data_for(task_type, key)
        try:
            adapter.fit(X, y, dict(adapter.default_params))
            metrics = adapter.evaluate(X, y)
            if key in _EXCLUDE_FROM_CORE:
                # 基线插件：只要求产出有限数值指标
                assert any(_finite(v) for v in metrics.values()), f"{key}: 无任何有限指标"
            else:
                required = set(_CORE_METRICS[task_type])
                if key in _COUNT_MODELS:
                    required = {"rmse"}
                missing = required - set(metrics)
                bad = {
                    k: v
                    for k, v in metrics.items()
                    if isinstance(v, float) and not math.isfinite(v) and k not in _NAN_OK
                }
                if missing:
                    failures.append(f"{key}: 缺核心指标 {sorted(missing)}")
                if bad:
                    failures.append(f"{key}: 指标非有限值 {bad}")
            adapter.explain(X)
            adapter.predict_artifacts(X, y)
        except Exception as exc:
            failures.append(f"{key}: {type(exc).__name__}: {str(exc)[:120]}")
    assert not failures, f"{task_type} 插件契约失败：\n  " + "\n  ".join(failures)


def test_deepsurv_full_lifecycle(registry: ModelRegistry) -> None:
    """DeepSurv：torch 已安装时必须跑通（pycox 0.3.0 的 predict_surv_df(times=)
    兼容问题已修复）；未安装时由下方显式状态测试覆盖。"""
    adapter = registry.get("deepsurv")
    if adapter is None:
        pytest.skip("torch/pycox 未安装，deepsurv 不在注册表")
    X, y = _survival_data()
    adapter.fit(X, y, {**adapter.default_params, "epochs": 3, "batch_size": 32, "hidden": [8]})
    metrics = adapter.evaluate(X, y)
    assert "c_index" in metrics and math.isfinite(float(metrics["c_index"]))


def test_default_params_are_json_serializable(registry: ModelRegistry) -> None:
    import json

    for r in registry.all():
        try:
            json.dumps(r.adapter.default_params)
        except (TypeError, ValueError) as exc:
            pytest.fail(f"{r.adapter.key}.default_params 不可 JSON 序列化: {exc}")


def test_capabilities_declared_consistently(registry: ModelRegistry) -> None:
    for r in registry.all():
        caps = r.adapter.capabilities
        assert isinstance(caps, dict), f"{r.adapter.key}.capabilities 须为 dict"
        # 声明支持 SHAP 的插件 explain 不能恒返回 None
        if caps.get("shap"):
            X, y = _data_for(r.adapter.task_types[0])
            r.adapter.fit(X, y, dict(r.adapter.default_params))
            assert r.adapter.explain(X) is not None, (
                f"{r.adapter.key} 声明 shap=True 但 explain 返回 None"
            )


def test_optional_torch_plugin_state_is_explicit() -> None:
    """torch 已安装则 deepsurv 必须注册；未安装则必须被拒绝——不允许中间态。"""
    r = ModelRegistry()
    r.load()
    has_torch = importlib.util.find_spec("torch") is not None
    loaded = r.get("deepsurv") is not None
    torch_state = "已" if has_torch else "未"
    ds_state = "已" if loaded else "未"
    assert loaded == has_torch, f"torch {torch_state}安装但 deepsurv {ds_state}加载：注册状态不一致"
