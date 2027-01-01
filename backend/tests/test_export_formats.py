"""P3：多格式导出（PDF/EPS/TIFF）与英文标签映射。"""

import io
import json
import logging
import zipfile

import pytest
from app.engines.reporting.chart_publication import (
    DEFAULT_LABEL_MAP,
    SUPPORTED_FORMATS,
    build_legends_markdown,
    render_figures,
    translate_label,
)
from app.services.report import _zip_figures
from PIL import Image


@pytest.fixture(autouse=True)
def _quiet_font_log():
    logging.getLogger("matplotlib.font_manager").setLevel(logging.ERROR)


def _love_chart() -> dict:
    return {
        "kind": "love_plot",
        "title": "基线均衡性",
        "data": {
            "rows": [
                {"variable": "高脂血症", "smd": 0.73, "imbalanced": True},
                {"variable": "术前Barthel指数", "smd": 0.30, "imbalanced": True},
                {"variable": "性别", "smd": 0.05, "imbalanced": False},
            ],
            "group_col": "入组分组(TRA/TFA)",
            "group_levels": ["TRA", "TFA"],
        },
        "image_uri": None,
    }


class TestLabelTranslation:
    @pytest.mark.parametrize(
        "src, expected",
        [
            ("高脂血症", "Hyperlipidaemia"),
            ("术前Barthel指数", "Pre-op Barthel index"),
            ("术后首次下床时间(h)", "Post-op first ambulation time (h)"),
            ("入组分组(TRA/TFA)", "Study group(TRA/TFA)"),
            ("出院时Barthel指数", "Discharge Barthel index"),
            ("术中并发症(有/无，注明)", "intraoperative complications (yes/no)"),
            ("男", "Male"),
            ("TRA", "TRA"),
        ],
    )
    def test_clinical_labels(self, src: str, expected: str) -> None:
        assert translate_label(src, DEFAULT_LABEL_MAP) == expected

    def test_exact_match_wins_over_substring(self) -> None:
        # 精确键 '高血压' 必须整体翻译，不能被单字 '高' 拆坏
        assert translate_label("高血压", DEFAULT_LABEL_MAP) == "Hypertension"

    def test_none_map_returns_input(self) -> None:
        assert translate_label("任何", None) == "任何"

    def test_custom_map_overrides(self) -> None:
        assert translate_label("年龄", {"年龄": "Age (years)"}) == "Age (years)"


class TestMultiFormat:
    def test_default_png_svg_only(self) -> None:
        figs = render_figures([_love_chart()])
        assert figs[0].png.startswith(b"\x89PNG")
        assert b"<svg" in figs[0].svg[:300]
        assert figs[0].pdf is None and figs[0].eps is None and figs[0].tiff is None

    def test_all_formats_have_correct_signatures(self) -> None:
        figs = render_figures([_love_chart()], formats=("png", "svg", "pdf", "eps", "tiff"))
        f = figs[0]
        assert f.pdf and f.pdf.startswith(b"%PDF")
        assert f.eps and f.eps.startswith(b"%!PS")
        assert f.tiff
        img = Image.open(io.BytesIO(f.tiff))
        # 宽度 = 声明的 width_in × 300 dpi（generic 预设单栏 3.55 in → 1065 px，≥ Elsevier 1063）
        assert img.size[0] == round(f.width_in * 300)
        assert img.size[0] >= 1063
        dpi = img.info.get("dpi", (0, 0))
        assert abs(float(dpi[0]) - 300) < 1

    def test_unknown_format_ignored(self) -> None:
        figs = render_figures([_love_chart()], formats=("png", "svg", "webp"))
        assert figs[0].pdf is None

    def test_english_labels_appear_in_svg(self) -> None:
        figs = render_figures([_love_chart()], label_map=DEFAULT_LABEL_MAP)
        svg = figs[0].svg.decode("utf-8", errors="replace")
        assert "Hyperlipidaemia" in svg
        assert "Pre-op Barthel index" in svg
        assert "高脂血症" not in svg

    def test_label_map_does_not_mutate_input(self) -> None:
        chart = _love_chart()
        render_figures([chart], label_map=DEFAULT_LABEL_MAP)
        assert chart["data"]["rows"][0]["variable"] == "高脂血症"


class TestZipPackaging:
    def test_default_zip_has_no_extra_formats(self) -> None:
        z = zipfile.ZipFile(io.BytesIO(_zip_figures([_love_chart()], task_type="group_comparison")))
        exts = {n.rsplit(".", 1)[-1] for n in z.namelist()}
        assert exts == {"png", "svg", "md", "json"}

    def test_en_zip_with_pdf_tiff(self) -> None:
        payload = _zip_figures(
            [_love_chart()], task_type="group_comparison", formats=("pdf", "tiff"), lang="en"
        )
        z = zipfile.ZipFile(io.BytesIO(payload))
        names = z.namelist()
        assert any(n.endswith(".pdf") for n in names)
        assert any(n.endswith(".tif") for n in names)  # tiff → .tif 扩展名
        legends = z.read("legends.md").decode("utf-8")
        assert ".pdf" in legends and ".tif" in legends
        # 原始 chart_assets 始终保留中文（可复现）
        ca = json.loads(z.read("chart_assets.json").decode("utf-8"))
        assert ca[0]["data"]["rows"][0]["variable"] == "高脂血症"

    def test_legends_list_only_generated_formats(self) -> None:
        figs = render_figures([_love_chart()])
        md = build_legends_markdown(figs, task_type="group_comparison")
        assert ".pdf" not in md and ".tif" not in md


def test_supported_formats_constant() -> None:
    assert set(SUPPORTED_FORMATS) == {"png", "svg", "pdf", "eps", "tiff"}
