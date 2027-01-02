"""T-FEAT 单元测试：期刊级图表渲染器（chart_publication）。

验证：300 dpi、精确版面宽度、SVG 保留文本、KM number-at-risk 表、
HR 森林图逐模型、空图跳过、legends 编号。
"""

import io
import re
import zipfile
from typing import ClassVar

import pytest
from app.engines.reporting.chart_publication import (
    JOURNAL_STYLES,
    build_legends_markdown,
    render_figures,
)
from app.services.report import _zip_figures
from PIL import Image


def _png(img_bytes: bytes) -> Image.Image:
    return Image.open(io.BytesIO(img_bytes))


def _assert_publication_png(fig, width_in: float | None = None) -> None:
    img = _png(fig.png)
    dpi = img.info.get("dpi", (300,))[0] or 300
    assert dpi == pytest.approx(300, abs=1)
    # 不变量：实际像素宽度 == fig.width_in 声明值（预设切换时两者同步，不引用模块常量副本）
    expected = width_in if width_in is not None else fig.width_in
    assert img.size[0] / dpi == pytest.approx(expected, abs=0.03), img.size
    assert fig.svg.startswith(b"<?xml") or b"<svg" in fig.svg[:200]


def _classification_charts() -> list[dict]:
    fpr = [0, 0.2, 0.4, 0.6, 0.8, 1]
    tpr = [0, 0.5, 0.7, 0.8, 0.9, 1]
    return [
        {
            "kind": "roc",
            "title": "ROC",
            "data": {
                "series": [
                    {"model_key": "logreg", "fpr": fpr, "tpr": tpr, "auc": 0.75},
                    {"model_key": "rf", "fpr": fpr, "tpr": tpr, "auc": 0.70},
                ]
            },
        },
        {
            "kind": "pr_curve",
            "title": "PR",
            "data": {
                "series": [
                    {
                        "model_key": "logreg",
                        "recall": [0, 0.5, 1],
                        "precision": [1, 0.6, 0.2],
                        "auprc": 0.4,
                    },
                ],
                "prevalence": 0.12,
            },
        },
        {
            "kind": "calibration",
            "title": "Cal",
            "data": {
                "series": [
                    {
                        "model_key": "logreg",
                        "prob_pred": [0.1, 0.3, 0.5],
                        "prob_true": [0.08, 0.35, 0.55],
                    },
                ]
            },
        },
        {
            "kind": "dca",
            "title": "DCA",
            "data": {
                "series": [
                    {
                        "model_key": "logreg",
                        "thresholds": [0.1, 0.3, 0.5],
                        "net_benefit": [0.05, 0.08, 0.02],
                    },
                ],
                "treat_all": {"thresholds": [0.1, 0.3, 0.5], "net_benefit": [0.02, 0.0, -0.1]},
            },
        },
        {
            "kind": "confusion_matrix",
            "title": "CM",
            "data": {
                "models": [
                    {"model_key": "logreg", "matrix": [[80, 10], [5, 15]], "labels": [0, 1]},
                ]
            },
        },
        {
            "kind": "feature_importance",
            "title": "FI",
            "data": {
                "features": ["age", "crp", "sex"],
                "series": [{"model_key": "logreg", "values": [0.6, 0.3, 0.1]}],
            },
        },
    ]


class TestClassificationFigures:
    def test_all_six_kinds_rendered(self) -> None:
        figs = render_figures(_classification_charts())
        assert [f.kind for f in figs] == [
            "roc",
            "pr_curve",
            "calibration",
            "dca",
            "confusion_matrix",
            "feature_importance",
        ]

    def test_single_column_width_and_dpi(self) -> None:
        figs = render_figures(_classification_charts()[:1])
        _assert_publication_png(figs[0])
        # 默认预设 generic 单栏 3.55 in = 1065 px ≥ Elsevier 单栏下限 1063 px
        assert figs[0].width_in == pytest.approx(JOURNAL_STYLES["generic"]["single_in"])
        assert _png(figs[0].png).size[0] >= 1063

    def test_svg_keeps_editable_text(self) -> None:
        figs = render_figures(_classification_charts()[:1])
        svg = figs[0].svg.decode("utf-8")
        assert len(re.findall(r"<text", svg)) >= 5
        assert "<image" not in svg  # 文本未被栅格化

    def test_figures_numbered_sequentially(self) -> None:
        figs = render_figures(_classification_charts())
        assert [f.figure_id for f in figs] == [f"Fig{i}" for i in range(1, 7)]

    def test_legends_markdown_has_every_figure(self) -> None:
        figs = render_figures(_classification_charts())
        md = build_legends_markdown(figs, task_type="classification")
        assert md.startswith("# Figure Legends (classification, 中文)")
        for f in figs:
            assert f"## {f.figure_id}." in md
        # 图注模板本身是英文；此前的 "English legend:" 标签对中文模式是误导（已改为按语言标注）
        assert "Legend (中文):" in md
        assert "English legend:" not in md


class TestKaplanMeier:
    def _km_chart(self) -> dict:
        return {
            "kind": "km",
            "title": "KM",
            "data": {
                "series": [
                    {
                        "model_key": "coxph",
                        "group": "低风险",
                        "times": [0, 10, 20, 30],
                        "survival": [1, 0.9, 0.8, 0.75],
                        "n": 50,
                        "n_events": 10,
                    },
                    {
                        "model_key": "coxph",
                        "group": "高风险",
                        "times": [0, 10, 20, 30],
                        "survival": [1, 0.7, 0.5, 0.4],
                        "n": 50,
                        "n_events": 25,
                    },
                ],
                "at_risk": {
                    "times": [0, 10, 20, 30],
                    "counts": {"低风险": [50, 45, 40, 38], "高风险": [50, 35, 22, 18]},
                    "logrank_p": 0.0042,
                    "model_key": "coxph",
                },
            },
        }

    def test_km_renders_with_at_risk_table(self) -> None:
        figs = render_figures([self._km_chart()])
        assert len(figs) == 1
        _assert_publication_png(figs[0])
        assert "Log-rank" in figs[0].legend_zh
        assert "p < 0.001" not in figs[0].legend_zh  # 0.0042 → "p = 0.004"
        assert "p = 0.004" in figs[0].legend_zh

    def test_km_without_at_risk_renders_single_column(self) -> None:
        chart = self._km_chart()
        chart["data"].pop("at_risk")
        figs = render_figures([chart])
        _assert_publication_png(figs[0])

    def test_km_overall_curve_with_ci_renders(self) -> None:
        chart = {
            "kind": "km",
            "title": "KM",
            "data": {
                "series": [
                    {
                        "model_key": "km",
                        "group": "总体",
                        "times": [0, 5, 10],
                        "survival": [1, 0.9, 0.8],
                        "ci_lower": [1, 0.85, 0.72],
                        "ci_upper": [1, 0.95, 0.88],
                    }
                ]
            },
        }
        figs = render_figures([chart])
        assert len(figs) == 1


class TestForestPlots:
    def test_cindex_forest(self) -> None:
        chart = {
            "kind": "cindex_forest",
            "title": "C",
            "data": {
                "rows": [
                    {"model_key": "coxph", "c_index": 0.72, "ci_lower": 0.68, "ci_upper": 0.76},
                    {"model_key": "rsf", "c_index": 0.69, "ci_lower": 0.65, "ci_upper": 0.73},
                ]
            },
        }
        figs = render_figures([chart])
        assert len(figs) == 1
        _assert_publication_png(figs[0])

    def test_hr_forest_one_figure_per_model(self) -> None:
        chart = {
            "kind": "hr_forest",
            "title": "HR",
            "data": {
                "models": [
                    {
                        "model_key": "coxph",
                        "rows": [
                            {"feature": "age", "hr": 1.05, "ci_lower": 1.01, "ci_upper": 1.09},
                            {"feature": "sex", "hr": 0.8, "ci_lower": 0.6, "ci_upper": 1.0},
                        ],
                    },
                    {
                        "model_key": "deepsurv",
                        "rows": [
                            {"feature": "age", "hr": 1.03, "ci_lower": 1.0, "ci_upper": 1.06},
                        ],
                    },
                ]
            },
        }
        figs = render_figures([chart])
        assert len(figs) == 2  # 修复原版只取首个模型
        assert "coxph" in figs[0].legend_zh
        assert "deepsurv" in figs[1].legend_zh


class TestRobustness:
    def test_rendering_does_not_pollute_global_rcparams(self) -> None:
        """回归：模块级 rcParams.update 曾把 font.sans-serif 改成 Arial，
        导致同进程 chart_png 的中文优先字体被覆盖（test_cjk_font_configured 失败）。"""
        import matplotlib

        before = list(matplotlib.rcParams["font.sans-serif"])
        render_figures(_classification_charts())
        assert list(matplotlib.rcParams["font.sans-serif"]) == before

    def test_empty_series_figure_is_skipped(self) -> None:
        figs = render_figures([{"kind": "roc", "title": "x", "data": {"series": []}}])
        assert figs == []

    def test_unknown_kind_is_ignored(self) -> None:
        figs = render_figures([{"kind": "hologram", "title": "x", "data": {}}])
        assert figs == []

    def test_bad_data_does_not_crash_batch(self) -> None:
        charts = [
            {"kind": "roc", "title": "bad", "data": {"series": [{"model_key": "x"}]}},  # 缺 fpr/tpr
            *_classification_charts()[:1],
        ]
        figs = render_figures(charts)
        assert len(figs) == 1
        assert figs[0].figure_id == "Fig1"  # 编号仍连续


class TestJournalCompliance:
    """期刊投稿兼容性：字体嵌入类型、英文模式下的标题/图注语言、legends.md 标签。"""

    def test_pdf_eps_embed_truetype(self) -> None:
        """Elsevier/Wiley 等要求 TrueType(Type 42) 嵌入；matplotlib 默认 Type 3 可能被拒。"""
        from app.engines.reporting.chart_publication import _RC

        assert _RC["pdf.fonttype"] == 42
        assert _RC["ps.fonttype"] == 42

    def test_english_mode_translates_title_model_and_marks_lang(self) -> None:
        """回归：英文模式下标题曾硬取中文表；模型名曾不翻译；
        引擎生成的标题（"ROC 曲线对比"）与权威表（"ROC 曲线"）不同，曾走翻译分支残留中文。"""
        charts = [
            {
                "kind": "roc",
                "title": "ROC 曲线对比",  # 引擎 charts.py 的真实标题，不在 _KIND_TITLES 里
                "data": {
                    "series": [{"model_key": "逻辑回归", "fpr": [0, 1], "tpr": [0, 1], "auc": 0.7}]
                },
            }
        ]
        from app.engines.reporting.chart_publication import DEFAULT_LABEL_MAP

        figs = render_figures(charts, label_map=DEFAULT_LABEL_MAP)
        assert len(figs) == 1
        assert figs[0].title_zh == "ROC curves"  # 不只是"含 ROC"
        assert "曲线" not in figs[0].title_zh
        assert "Logistic regression" in figs[0].legend_zh
        assert "逻辑回归" not in figs[0].legend_zh
        assert figs[0].extra["label_lang"] == "en"

    def test_confusion_matrix_width_follows_preset(self) -> None:
        """回归：混淆矩阵曾硬编码 2.2 in/模型，不受期刊样式控制（中华系列下仍 112 mm）。"""
        chart = {
            "kind": "confusion_matrix",
            "title": "混淆矩阵",
            "data": {
                "models": [
                    {"model_key": "a", "matrix": [[10, 2], [3, 20]]},
                    {"model_key": "b", "matrix": [[9, 3], [4, 19]]},
                ]
            },
        }
        from app.engines.reporting.chart_publication import JOURNAL_STYLES

        fig = render_figures([chart], style="cma")[0]
        expected = min(
            JOURNAL_STYLES["cma"]["double_in"], 0.5 * JOURNAL_STYLES["cma"]["single_in"] * 2
        )
        assert fig.width_in == pytest.approx(expected, abs=0.01)
        _assert_publication_png(fig)  # 实际像素与声明一致
        assert _png(fig.png).size[0] / 300 * 25.4 <= 76.0  # 中华系列半栏（75 mm + 浮点余量）

    def test_chinese_mode_keeps_title_and_marks_zh(self) -> None:
        charts = [
            {
                "kind": "roc",
                "title": "ROC 曲线",
                "data": {
                    "series": [{"model_key": "逻辑回归", "fpr": [0, 1], "tpr": [0, 1], "auc": 0.7}]
                },
            }
        ]
        figs = render_figures(charts)
        assert figs[0].title_zh == "ROC 曲线"
        assert "逻辑回归" in figs[0].legend_zh
        assert figs[0].extra["label_lang"] == "zh"

    def test_legends_md_labels_follow_language(self) -> None:
        """回归：legends.md 曾把中文图注标成 'English legend'。"""
        charts = [{"kind": "roc", "title": "ROC", "data": _classification_charts()[0]["data"]}]
        zh = build_legends_markdown(render_figures(charts), task_type="classification")
        assert "Legend (中文)" in zh
        assert "English legend" not in zh

        from app.engines.reporting.chart_publication import DEFAULT_LABEL_MAP

        en = build_legends_markdown(
            render_figures(charts, label_map=DEFAULT_LABEL_MAP),
            task_type="classification",
            label_lang="en",
        )
        assert "Legend (English)" in en
        assert "(classification, English)" in en


class TestJournalStylePresets:
    """每个预设的实际像素宽度必须落在它声称的期刊要求区间内（防止数值写错）。"""

    ROC: ClassVar[dict] = {
        "kind": "roc",
        "title": "ROC",
        "data": {"series": [{"model_key": "m", "fpr": [0, 1], "tpr": [0, 1], "auc": 0.7}]},
    }

    def _png_width_in(self, style: str) -> float:
        from app.engines.reporting.chart_publication import render_figures as rf

        fig = rf([self.ROC], style=style)[0]
        return _png(fig.png).size[0] / 300

    def test_generic_meets_elsevier_single_column_min(self) -> None:
        # Elsevier：单栏最小 1063 px @300 dpi；Wiley：宽度 80–180 mm
        assert _png(render_figures([self.ROC], style="generic")[0].png).size[0] >= 1063
        s = JOURNAL_STYLES["generic"]
        assert 80 <= s["single_in"] * 25.4 <= 180
        assert 80 <= s["double_in"] * 25.4 <= 180

    def test_cma_within_zhonghua_limits(self) -> None:
        # 《中华医学杂志》稿约：半栏 ≤7.5 cm，通栏 ≤17.0 cm
        s = JOURNAL_STYLES["cma"]
        assert s["single_in"] * 25.4 <= 75.0
        assert s["double_in"] * 25.4 <= 170.0
        assert self._png_width_in("cma") == pytest.approx(2.95, abs=0.03)

    def test_oxford_matches_guideline(self) -> None:
        # Oxford Journals：单栏 85 mm
        assert JOURNAL_STYLES["oxford"]["single_in"] * 25.4 == pytest.approx(85, abs=1)
        assert self._png_width_in("oxford") == pytest.approx(3.35, abs=0.03)

    def test_every_preset_declares_source(self) -> None:
        for key, p in JOURNAL_STYLES.items():
            assert p["source"], key
            assert p["label"], key
            assert 6 <= p["font_pt"] <= 9, key  # 期刊正文 7–9 pt 区间，允许略窄

    def test_unknown_style_rejected(self) -> None:
        with pytest.raises(ValueError, match="未知期刊样式"):
            render_figures([self.ROC], style="nature-x")

    def test_style_is_restored_after_render(self) -> None:
        """预设切换不得泄漏：渲染 cma 后模块全局宽度必须还原到加载时的默认值。"""
        import app.engines.reporting.chart_publication as cp

        before = (cp.SINGLE_COL_IN, cp.DOUBLE_COL_IN)
        render_figures([self.ROC], style="cma")
        assert before == (cp.SINGLE_COL_IN, cp.DOUBLE_COL_IN)
        assert self._png_width_in("generic") == pytest.approx(
            JOURNAL_STYLES["generic"]["single_in"], abs=0.03
        )


class TestZipPackaging:
    def test_zip_contains_png_svg_legends_json(self) -> None:
        charts = _classification_charts()[:2]
        payload = _zip_figures(charts, task_type="classification")
        zf = zipfile.ZipFile(io.BytesIO(payload))
        names = zf.namelist()
        assert "legends.md" in names
        assert "chart_assets.json" in names
        assert sum(n.endswith(".png") for n in names) == 2
        assert sum(n.endswith(".svg") for n in names) == 2
        assert names[0].startswith("figures/Fig1_")

    def test_zip_deduplicates_same_stem(self) -> None:
        charts = [
            {
                "kind": "hr_forest",
                "title": "HR",
                "data": {
                    "models": [
                        {
                            "model_key": "a",
                            "rows": [{"feature": "x", "hr": 1.1, "ci_lower": 1.0, "ci_upper": 1.2}],
                        },
                        {
                            "model_key": "b",
                            "rows": [{"feature": "x", "hr": 1.2, "ci_lower": 1.0, "ci_upper": 1.4}],
                        },
                    ]
                },
            },
        ]
        payload = _zip_figures(charts, task_type="survival")
        names = zipfile.ZipFile(io.BytesIO(payload)).namelist()
        pngs = [n for n in names if n.endswith(".png")]
        assert len(pngs) == 2
        assert len(set(pngs)) == 2
