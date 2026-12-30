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
