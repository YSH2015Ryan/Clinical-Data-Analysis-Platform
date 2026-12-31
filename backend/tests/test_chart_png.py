"""图表 PNG 字体规范（docs/10 §2.1）：CJK 字体按本机实际安装探测，中文不得缺字。

用户数据集列名可为中文（特征重要性 Y 轴等）。此前硬编码 'Noto Sans CJK SC'
（仅 Linux 存在）导致 Windows/macOS 上中文渲染为缺字方块（T-FIX）。
"""

import warnings

import matplotlib
from app.engines.reporting.chart_png import chart_to_png
from app.engines.reporting.chart_publication import _CJK_FONT, _FAMILY_CHAIN


def test_cjk_font_detected_and_in_chain() -> None:
    # 本机必须探测到一个 CJK 字体并放进回退链（Linux 为 Noto Sans CJK SC，
    # Windows 为 Microsoft YaHei 等）；找不到意味着中文必然乱码
    assert _CJK_FONT is not None, "未探测到任何 CJK 字体，中文标签将渲染为缺字方块"
    assert _CJK_FONT in _FAMILY_CHAIN
    assert matplotlib.rcParams["axes.unicode_minus"] is False


def test_font_family_is_list_for_per_glyph_fallback() -> None:
    # matplotlib 只对 family 列表做逐字形回退；设成 'sans-serif' 字符串会整体
    # 切换到首个字体（Arial）而丢失中文字形
    chain = matplotlib.rcParams["font.family"]
    assert isinstance(chain, list)
    # 链中每个字体都须在本机真实存在（否则 findfont 每次渲染告警刷屏）；
    # 至少一个西文字体（Arial/Helvetica/DejaVu 均可——Linux CI 无 Arial）+ CJK 字体
    from matplotlib import font_manager

    available = {f.name for f in font_manager.fontManager.ttflist}
    assert all(f in available for f in chain), f"字体链含本机不存在的字体: {chain}"
    assert any(f in ("Arial", "Helvetica", "DejaVu Sans") for f in chain), chain
    assert _CJK_FONT in chain


def test_chinese_feature_names_render() -> None:
    chart = {
        "kind": "feature_importance",
        "data": {
            "features": ["年龄", "体重指数", " smoking"],
            "series": [{"model_key": "rf", "values": [0.5, 0.3, 0.2]}],
        },
    }
    with warnings.catch_warnings(record=True) as w:
        warnings.simplefilter("always")
        png = chart_to_png(chart)  # type: ignore[arg-type]
    assert png is not None and png.startswith(b"\x89PNG")
    missing = [x for x in w if "missing from font" in str(x.message)]
    assert not missing, f"中文字形缺失: {[str(m.message) for m in missing][:3]}"


def test_chart_to_png_emits_no_missing_glyph_warnings() -> None:
    chart = {
        "kind": "roc",
        "data": {"series": [{"model_key": "逻辑回归", "fpr": [0, 1], "tpr": [0, 1], "auc": 0.8}]},
    }
    with warnings.catch_warnings(record=True) as w:
        warnings.simplefilter("always")
        png = chart_to_png(chart)  # type: ignore[arg-type]
    assert png and png.startswith(b"\x89PNG")
    assert not [x for x in w if "missing from font" in str(x.message)]


def test_chart_to_b64_returns_data() -> None:
    from app.engines.reporting.chart_png import chart_to_b64

    chart = {
        "kind": "roc",
        "data": {"series": [{"model_key": "m", "fpr": [0, 1], "tpr": [0, 1], "auc": 0.7}]},
    }
    assert chart_to_b64(chart)  # type: ignore[arg-type]


class TestGroupComparisonKindsFallback:
    """回归（E2E 抓到）：报告内嵌图渲染器不认识组间比较的 4 种 kind，报告里一张图都没有。

    chart_to_png 对本模块未实现的 kind 回退到 chart_publication 渲染器。
    """

    def _charts(self) -> dict[str, dict]:
        return {
            "love_plot": {"rows": [{"variable": "高脂血症", "smd": 0.7, "imbalanced": True}]},
            "outcome_forest": {
                "rows": [
                    {"column": "术后住院天数", "effect": 0.5, "ci_lower": -0.2, "ci_upper": 1.2}
                ],
                "log_scale": False,
                "x_label": "β",
            },
            "outcome_distribution": {
                "panels": [
                    {"column": "下床时间", "groups": [{"label": "TRA", "values": [3, 3.5, 4]}]}
                ],
                "group_levels": ["TRA"],
            },
            "subgroup_forest": {
                "rows": [
                    {
                        "variable": "性别",
                        "level": "男",
                        "effect": 20,
                        "ci_lower": 18,
                        "ci_upper": 22,
                        "interaction_p": 0.3,
                    }
                ],
                "log_scale": False,
                "x_label": "β",
            },
        }

    def test_all_group_comparison_kinds_render_in_report(self) -> None:
        for kind, data in self._charts().items():
            png = chart_to_png({"kind": kind, "title": "x", "data": data})
            assert png and png.startswith(b"\x89PNG"), f"{kind} 未渲染"

    def test_fallback_does_not_pollute_global_rcparams(self) -> None:
        before = list(matplotlib.rcParams["font.family"])
        chart_to_png({"kind": "love_plot", "title": "x", "data": self._charts()["love_plot"]})
        assert list(matplotlib.rcParams["font.family"]) == before

    def test_unknown_kind_still_returns_none(self) -> None:
        assert chart_to_png({"kind": "hologram", "title": "x", "data": {}}) is None
