"""期刊级图表渲染器（T-FEAT：Publication-ready figures）。

与 ``chart_png.py`` 共用同一份 ChartAsset JSON（docs/09 §3 单数据源），只替换
渲染层：面向期刊投稿的排版规范，而非网页缩略图。

规范来源：
- 分辨率：位图 ≥300 dpi；同时输出 SVG/PDF/EPS 矢量供排版软件二次处理；
- 字体：Arial/Helvetica（回退 DejaVu Sans），正文 7–9 pt；PDF/EPS 嵌入 TrueType；
- 尺寸：按目标期刊的栏宽——通用 90/180 mm（Elsevier、Wiley），中华系列 75/170 mm，
  Oxford 85/170 mm；见 ``JOURNAL_STYLES``（每条附来源）；
- 配色：色盲友好调色板（Okabe-Ito）；
- 坐标轴：四边框去掉顶/右（despine），刻度朝外。

每张图返回 ``PublicationFigure``（png/svg 字节 + 自动生成的图注）。
单图失败不阻断整包（返回 None 并记录原因）。
"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt
import numpy as np
from matplotlib import font_manager

# ---- 中文字体探测（T-FIX：中文标签乱码修复）----
# matplotlib 的 font.sans-serif 是逐字符回退链（≥3.6），但前提是链里每个字体名
# 在本机真实存在。此前硬编码 'Noto Sans CJK SC'——该名只在 Linux 的 fonts-noto-cjk
# 包中存在；Windows/macOS 上叫别的名字，于是中文字形回退到 DejaVu Sans（无 CJK）
# 而渲染成缺字方块。这里按平台/实际安装探测一个可用的 CJK 字体插入链中。
_CJK_FONT_CANDIDATES = (
    # 顺序即优先级：优先静态字重（非 Variable Font）的字体，避免 findfont 回退到 weight=100
    "Noto Sans CJK SC",  # Linux（Docker 镜像 fonts-noto-cjk，静态）
    "Source Han Sans SC",  # 思源黑体（Adobe/Google，静态）
    "Source Han Sans CN",
    "Microsoft YaHei",  # Windows 自带（静态，含完整拉丁字形）
    "PingFang SC",  # macOS 自带
    "Hiragino Sans GB",
    "SimHei",  # Windows 自带（静态）
    "WenQuanYi Micro Hei",
    "WenQuanYi Zen Hei",
    "Noto Sans SC",  # Google Fonts 可变字体版（最后备选，weight 探测可能异常）
)


def _detect_cjk_font() -> str | None:
    """返回本机 matplotlib 字体表中第一个存在的 CJK 字体名；找不到返回 None。"""
    available = {f.name for f in font_manager.fontManager.ttflist}
    for name in _CJK_FONT_CANDIDATES:
        if name in available:
            return name
    return None


_CJK_FONT = _detect_cjk_font()
# 西文优先 Arial/Helvetica（期刊惯例），中文逐字符回退到探测到的 CJK 字体。
# 关键：font.family 必须直接给字体列表（而非 family=sans-serif + sans-serif 列表），
# matplotlib ≥3.6 只对 family 列表做逐字形回退；rcParams 的 sans-serif 列表仅在
# 首个字体不存在时整体切换，不按字符回退（T-FIX：中文标签乱码修复）。
# 只放入本机实际存在的西文字体，否则 matplotlib 每次渲染都打 findfont 警告刷屏日志。
# Linux 发行版通常没有 Arial/Helvetica，但有 Liberation Sans（Arial 度量兼容）或 DejaVu。
_available_fonts = {f.name for f in font_manager.fontManager.ttflist}
_FAMILY_CHAIN = [f for f in ("Arial", "Helvetica", "Liberation Sans") if f in _available_fonts]
if not _FAMILY_CHAIN:
    _FAMILY_CHAIN.append("DejaVu Sans")  # 兜底西文（matplotlib 自带，必然存在）
if _CJK_FONT:
    _FAMILY_CHAIN.append(_CJK_FONT)
if "DejaVu Sans" not in _FAMILY_CHAIN:
    _FAMILY_CHAIN.append("DejaVu Sans")

# ---- 期刊级样式（作用域化：不污染全局 rcParams）----
# 注意：不能在模块级 rcParams.update()。matplotlib rcParams 是进程全局状态，
# 这里改了 font.family 会把同进程的 chart_png.py 一起改掉，造成跨模块回归。
# 每个 figure 用 plt.rc_context(_RC) 包裹，渲染结束自动还原。
_RC: dict[str, Any] = {
    "font.family": _FAMILY_CHAIN,
    "font.size": 8,
    "axes.titlesize": 9,
    "axes.labelsize": 8,
    "xtick.labelsize": 7,
    "ytick.labelsize": 7,
    "legend.fontsize": 7,
    "axes.linewidth": 0.8,
    "axes.spines.top": False,
    "axes.spines.right": False,
    "xtick.direction": "out",
    "ytick.direction": "out",
    "xtick.major.width": 0.8,
    "ytick.major.width": 0.8,
    "axes.unicode_minus": False,
    "svg.fonttype": "none",  # SVG 保留文本可编辑（期刊排版要求）
    # PDF/EPS 嵌入 TrueType（Type 42）：Elsevier/Wiley/Lancet 等要求可编辑字体；
    # matplotlib 默认 Type 3 在部分排版系统显示异常或被投稿系统拒绝。
    "pdf.fonttype": 42,
    "ps.fonttype": 42,
    "figure.dpi": 300,
    "savefig.dpi": 300,
    # 期刊要求精确版面宽度（3.5 in 单栏），不能用 bbox_inches="tight" 裁剪
    # （会把 3.5 in 裁成 ~3.16 in）；改用 constrained_layout 自动留边。
    "savefig.bbox": "standard",
    "figure.constrained_layout.use": True,
    "figure.constrained_layout.w_pad": 0.04,
    "figure.constrained_layout.h_pad": 0.04,
}

# 分层字号（标题 > 正文 > 刻度/图例）。期刊预设按 font_pt / 8 等比缩放全部层级。
_FONT_SIZE_KEYS = (
    "font.size",
    "axes.titlesize",
    "axes.labelsize",
    "xtick.labelsize",
    "ytick.labelsize",
    "legend.fontsize",
)
_FONT_BASE_PT = 8.0  # _RC["font.size"]，预设 font_pt 的参照

# Okabe-Ito 色盲友好调色板
PALETTE = [
    "#0072B2",  # 蓝
    "#D55E00",  # 朱红
    "#009E73",  # 绿
    "#CC79A7",  # 粉紫
    "#E69F00",  # 橙
    "#56B4E9",  # 天蓝
    "#F0E442",  # 黄
    "#000000",  # 黑
]

_SINGLE_COL_IN_DEFAULT = 3.5
_DOUBLE_COL_IN_DEFAULT = 7.2
# 当前生效的版面宽度（in）。render_figures(style=...) 按预设临时覆盖，渲染后还原。
SINGLE_COL_IN: float = _SINGLE_COL_IN_DEFAULT
DOUBLE_COL_IN: float = _DOUBLE_COL_IN_DEFAULT

# 期刊样式预设：版面宽度（in）+ 字号（pt）。数值来源见各条目注释；"generic" 同时满足
# Wiley（80–180 mm）与 Elsevier（单栏 ≥1063 px@300 dpi = 3.54 in），但不满足中华系列。
# 中文字号略大于西文：CJK 字形在相同 pt 下视觉偏小。
JOURNAL_STYLES: dict[str, dict[str, Any]] = {
    "generic": {
        "label": "通用（Elsevier / Wiley / Lancet）",
        "single_in": 3.55,  # 90 mm；Elsevier 单栏 ≥1063 px / 300 dpi（3.54 in 恰好 1062，差 1 px）
        "double_in": 7.08,  # 180 mm 以内（Wiley 上限 180 mm；7.09 in = 180.1 mm 会超出）
        "font_pt": 8,
        "source": "Wiley 80–180 mm；Elsevier 单栏 ≥1063 px",
    },
    "cma": {
        # 《中华医学杂志》稿约：半栏图 ≤7.5 cm，通栏图 ≤17.0 cm
        "label": "中华系列（CMA）",
        "single_in": 2.95,  # 75 mm
        "double_in": 6.69,  # 170 mm
        "font_pt": 7.5,  # 版面窄 16%，字号同步缩小避免拥挤
        "source": "中华医学杂志稿约 2023：半栏 ≤7.5 cm、通栏 ≤17.0 cm",
    },
    "oxford": {
        # Oxford Journals（J Infect Dis 等）图稿指南：单栏 85 mm，双栏 106–176 mm
        "label": "Oxford Journals 系列",
        "single_in": 3.35,  # 85 mm
        "double_in": 6.69,  # 170 mm（区间中段，兼顾页高）
        "font_pt": 8,
        "source": "Oxford Journals figure guidelines: 85 mm / 106–176 mm",
    },
}
DEFAULT_STYLE = "generic"


@dataclass
class PublicationFigure:
    figure_id: str  # Fig1, Fig2, ...
    kind: str
    title_zh: str
    legend_zh: str  # 自动生成的图注（中文，供论文使用）
    png: bytes
    svg: bytes
    width_in: float
    extra: dict[str, Any] = field(default_factory=dict)
    # P3：期刊投稿常用矢量/位图格式（按需生成，None = 未请求）
    pdf: bytes | None = None
    eps: bytes | None = None
    tiff: bytes | None = None

    def extension_for(self, fmt: str) -> str:
        return {"tiff": "tif"}.get(fmt, fmt)


# 期刊可接受的导出格式（png/svg 默认必出；其余按需）
SUPPORTED_FORMATS: tuple[str, ...] = ("png", "svg", "pdf", "eps", "tiff")


def _save(fig: Any, formats: tuple[str, ...] = ("png", "svg")) -> dict[str, bytes]:
    """按请求格式导出；matplotlib 的 PDF/EPS 走矢量后端，TIFF 为 300 dpi 位图。"""
    import io

    out: dict[str, bytes] = {}
    for fmt in formats:
        if fmt not in SUPPORTED_FORMATS:
            continue
        buf = io.BytesIO()
        if fmt == "tiff":
            fig.savefig(buf, format="tiff", dpi=300, pil_kwargs={"compression": "tiff_lzw"})
        else:
            fig.savefig(buf, format=fmt)
        out[fmt] = buf.getvalue()
    plt.close(fig)
    return out


# ---- 英文标签映射（P3：投英文期刊时把中文列名/分组名换为英文，只改显示不改数据）----

# 常见中文临床变量名 → 英文（可被调用方的 label_map 覆盖/扩展）。
# 翻译按"精确匹配优先，否则最长键子串替换"进行，因此复合列名（术前Barthel指数、
# 术后首次下床时间(h)）需要各词干都在表中：术前/术后/首次/下床时间/住院天数/指数。
DEFAULT_LABEL_MAP: dict[str, str] = {
    # 基线
    "年龄": "Age",
    "性别": "Sex",
    "男": "Male",
    "女": "Female",
    "BMI": "BMI",
    "吸烟史": "Smoking history",
    "饮酒史": "Alcohol history",
    "高血压": "Hypertension",
    "糖尿病": "Diabetes",
    "高脂血症": "Hyperlipidaemia",
    "冠心病": "Coronary artery disease",
    "房颤": "Atrial fibrillation",
    "既往脑卒中史": "Prior stroke",
    "脑卒中": "Stroke",
    "术前抗血小板药": "Pre-op antiplatelet",
    "抗血小板药": "Antiplatelet",
    "头颈动脉狭窄程度": "Carotid stenosis grade",
    "狭窄程度": "Stenosis grade",
    "轻度/中度/重度": "mild/moderate/severe",
    "病变侧别": "Lesion side",
    "左/右/双侧": "left/right/bilateral",
    # 时序词干（复合列名）
    "术前": "Pre-op ",
    "术后": "Post-op ",
    "出院": "Discharge ",
    "入院": "Admission ",
    "首次": "first ",
    "下床时间": "ambulation time",
    "住院天数": "hospital stay",
    "总住院天数": "total hospital stay",
    "手术时长": "operative time",
    "支架数量": "stent count",
    "使用保护伞": "protection device",
    "术中并发症": "intraoperative complications",
    "并发症": "complications",
    "(有/无，注明)": " (yes/no)",
    "(有/无)": " (yes/no)",
    "(是/否)": " (yes/no)",
    "(轻度/中度/重度)": " (mild/moderate/severe)",
    "(左/右/双侧)": " (left/right/bilateral)",
    "出院时": "Discharge ",
    "指数": " index",
    "Barthel": "Barthel",
    # 分组/干预
    "入组分组": "Study group",
    "分组": "Group",
    "组别": "Group",
    "入路": "Access route",
    "干预": "Intervention",
    "治疗": "Treatment",
    # 取值
    "是": "Yes",
    "否": "No",
    "有": "Yes",
    "无": "No",
    "低": "Low",
    "高": "High",
    "中": "Medium",
    "轻度": "Mild",
    "中度": "Moderate",
    "重度": "Severe",
    "左": "Left",
    "右": "Right",
    "双侧": "Bilateral",
    # 单位
    "(h)": " (h)",
    "(d)": " (d)",
    "(min)": " (min)",
    "(枚)": "",
    "(kg/m²)": " (kg/m²)",
}


def translate_label(label: str, label_map: dict[str, str] | None) -> str:
    """精确匹配优先；否则按最长键做子串替换（'术前Barthel指数' → 'Pre-op Barthel index'）。"""
    if not label_map:
        return label
    if label in label_map:
        return label_map[label]
    out = label
    for key in sorted(label_map, key=len, reverse=True):
        if key and key in out:
            out = out.replace(key, label_map[key])
    return out


def _translate_chart(chart: dict[str, Any], label_map: dict[str, str] | None) -> dict[str, Any]:
    """深拷贝一份 ChartAsset，把 data 里的中文标签（variable/column/label/feature/level/group）
    替换为英文；title 也翻译。不改原 chart。"""
    if not label_map:
        return chart
    import copy

    c = copy.deepcopy(chart)
    _LABEL_KEYS = {"variable", "column", "label", "feature", "level", "group", "model_key", "name"}
    data = c.get("data") or {}

    def _walk(obj: Any) -> Any:
        if isinstance(obj, dict):
            for k, v in list(obj.items()):
                if k in _LABEL_KEYS and isinstance(v, str):
                    obj[k] = translate_label(v, label_map)
                elif k in _LABEL_KEYS and isinstance(v, list):
                    obj[k] = [translate_label(x, label_map) if isinstance(x, str) else x for x in v]
                else:
                    _walk(v)
        elif isinstance(obj, list):
            for item in obj:
                _walk(item)

    _walk(data)
    if isinstance(c.get("title"), str):
        c["title"] = translate_label(c["title"], label_map)
    return c


def _series(data: dict[str, Any]) -> list[dict[str, Any]]:
    return list(data.get("series") or [])


def _fmt_p(p: float | None) -> str:
    if p is None:
        return "p = n/a"
    return "p < 0.001" if p < 0.001 else f"p = {p:.3f}"


# --------------------------------------------------------------------------- #
# 各图型渲染                                                                   #
# --------------------------------------------------------------------------- #


def _require_series(data: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    s = _series(data)
    if not s:
        raise ValueError(f"{kind}: empty series")
    return s


def _render_roc(data: dict[str, Any]) -> tuple[Any, str]:
    fig, ax = plt.subplots(figsize=(SINGLE_COL_IN, SINGLE_COL_IN))
    for i, s in enumerate(_require_series(data, "roc")):
        color = PALETTE[i % len(PALETTE)]
        auc = s.get("auc")
        label = f"{s['model_key']} (AUC = {auc:.3f})" if auc is not None else s["model_key"]
        ax.plot(s["fpr"], s["tpr"], color=color, lw=1.4, label=label)
    ax.plot([0, 1], [0, 1], ls="--", color="grey", lw=0.8, label="Chance")
    ax.set_xlim(-0.01, 1.01)
    ax.set_ylim(-0.01, 1.01)
    ax.set_aspect("equal")
    ax.set_xlabel("1 − Specificity (False positive rate)")
    ax.set_ylabel("Sensitivity (True positive rate)")
    ax.legend(loc="lower right", frameon=False)
    models = ", ".join(s["model_key"] for s in _series(data))
    legend = (
        f"Receiver operating characteristic (ROC) curves for {models}. "
        "Diagonal dashed line indicates chance level (AUC = 0.5). AUC values are "
        "cross-validated means."
    )
    return fig, legend


def _render_pr(data: dict[str, Any]) -> tuple[Any, str]:
    fig, ax = plt.subplots(figsize=(SINGLE_COL_IN, SINGLE_COL_IN))
    for i, s in enumerate(_require_series(data, "figure")):
        color = PALETTE[i % len(PALETTE)]
        auprc = s.get("auprc")
        label = f"{s['model_key']} (AUPRC = {auprc:.3f})" if auprc is not None else s["model_key"]
        ax.plot(s["recall"], s["precision"], color=color, lw=1.4, label=label)
    prev = data.get("prevalence")
    if prev is not None:
        ax.axhline(float(prev), ls="--", color="grey", lw=0.8, label=f"Baseline ({prev:.2f})")
    ax.set_xlim(-0.01, 1.01)
    ax.set_ylim(-0.01, 1.05)
    ax.set_xlabel("Recall (Sensitivity)")
    ax.set_ylabel("Precision (Positive predictive value)")
    ax.legend(loc="upper right", frameon=False)
    legend = (
        "Precision–recall curves. Dashed line indicates the no-skill baseline equal to "
        "outcome prevalence. AUPRC values are derived from the pooled cross-validated "
        "ROC artefact."
    )
    return fig, legend


def _render_calibration(data: dict[str, Any]) -> tuple[Any, str]:
    fig, ax = plt.subplots(figsize=(SINGLE_COL_IN, SINGLE_COL_IN))
    for i, s in enumerate(_require_series(data, "figure")):
        color = PALETTE[i % len(PALETTE)]
        ax.plot(
            s["prob_pred"],
            s["prob_true"],
            marker="o",
            ms=3.5,
            lw=1.2,
            color=color,
            label=s["model_key"],
        )
    ax.plot([0, 1], [0, 1], ls="--", color="grey", lw=0.8, label="Perfect calibration")
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.set_aspect("equal")
    ax.set_xlabel("Predicted probability")
    ax.set_ylabel("Observed proportion")
    ax.legend(loc="upper left", frameon=False)
    legend = (
        "Calibration plots (reliability diagrams). Points closer to the diagonal indicate "
        "better agreement between predicted risk and observed outcome frequency."
    )
    return fig, legend


def _render_dca(data: dict[str, Any]) -> tuple[Any, str]:
    fig, ax = plt.subplots(figsize=(SINGLE_COL_IN, SINGLE_COL_IN * 0.8))
    for i, s in enumerate(_require_series(data, "figure")):
        color = PALETTE[i % len(PALETTE)]
        ax.plot(s["thresholds"], s["net_benefit"], color=color, lw=1.4, label=s["model_key"])
    treat_all = data.get("treat_all") or {}
    if treat_all:
        ax.plot(
            treat_all["thresholds"],
            treat_all["net_benefit"],
            ls="--",
            color="grey",
            lw=0.9,
            label="Treat all",
        )
    ax.axhline(0, ls=":", color="black", lw=0.8, label="Treat none")
    ax.set_ylim(min(-0.02, ax.get_ylim()[0]), None)
    ax.set_xlabel("Threshold probability")
    ax.set_ylabel("Net benefit")
    ax.legend(loc="upper right", frameon=False)
    legend = (
        "Decision curve analysis. Net benefit of each model across threshold probabilities "
        "compared with the strategies of treating all patients or treating none."
    )
    return fig, legend


def _render_confusion(data: dict[str, Any]) -> tuple[Any, str]:
    models = list(data.get("models") or [])
    if not models:
        raise ValueError("no confusion matrices")
    # 每模型占单栏的一半，总宽不超过双栏；与调用处 rendered 的 width_in 用同一公式
    width = min(DOUBLE_COL_IN, 0.5 * SINGLE_COL_IN * len(models))
    fig, axes = plt.subplots(1, len(models), figsize=(width, 2.4))
    axes_list = [axes] if len(models) == 1 else list(axes)
    for ax, m in zip(axes_list, models, strict=True):
        matrix = np.asarray(m["matrix"], dtype=float)
        labels = [str(x) for x in m.get("labels", [0, 1])]
        im = ax.imshow(matrix, cmap="Blues", vmin=0)
        total = matrix.sum()
        for (i, j), v in np.ndenumerate(matrix):
            pct = v / total * 100 if total else 0
            ax.text(j, i, f"{int(v)}\n({pct:.1f}%)", ha="center", va="center", fontsize=7)
        ax.set_xticks(range(len(labels)), labels)
        ax.set_yticks(range(len(labels)), labels)
        ax.set_xlabel("Predicted")
        ax.set_ylabel("Observed")
        ax.set_title(str(m["model_key"]))
        for spine in ax.spines.values():
            spine.set_visible(False)
    fig.colorbar(im, ax=axes_list, fraction=0.046, pad=0.04, label="Count")
    legend = (
        "Confusion matrices at the default classification threshold (0.5). Rows are observed "
        "classes, columns predicted classes; cell annotations show counts and column percentages."
    )
    return fig, legend


def _render_km(data: dict[str, Any]) -> tuple[Any, str]:
    """KM 曲线 + number-at-risk 表（期刊 KM 图的标志性元素）。"""
    series = _require_series(data, "km")
    risk_groups = [s for s in series if s.get("group") != "总体"]
    use_risk = bool(risk_groups)
    to_plot = risk_groups if use_risk else series
    at_risk = data.get("at_risk") if use_risk else None

    # 无 at-risk 表时按单栏版面；有表时双栏
    width_in = DOUBLE_COL_IN if at_risk else SINGLE_COL_IN
    fig = plt.figure(figsize=(width_in, 3.8 if at_risk else 3.5), layout="constrained")
    gs = fig.add_gridspec(2, 1, height_ratios=[4, 1.1] if at_risk else [1, 0])
    ax = fig.add_subplot(gs[0])
    axr = fig.add_subplot(gs[1], sharex=ax) if at_risk else None

    model_keys: list[str] = []
    for s in to_plot:
        if s["model_key"] not in model_keys:
            model_keys.append(s["model_key"])
    # 只画第一个有风险分组模型的曲线，避免多模型叠加不可读
    km_model = model_keys[0] if model_keys else None
    for i, s in enumerate(to_plot):
        if s["model_key"] != km_model:
            continue
        color = PALETTE[i % len(PALETTE)]
        n, ne = s.get("n"), s.get("n_events")
        label = s["group"]
        if n is not None:
            label += f" (n = {n}, events = {ne if ne is not None else 'n/a'})"
        ax.step(s["times"], s["survival"], where="post", color=color, lw=1.5, label=label)
        if s.get("ci_lower") and s.get("ci_upper"):
            ax.fill_between(
                s["times"],
                s["ci_lower"],
                s["ci_upper"],
                step="post",
                color=color,
                alpha=0.15,
                lw=0,
            )
    ax.set_ylim(0, 1.02)
    ax.set_xlim(0, None)
    ax.set_xlabel("Time" if not at_risk else "")
    ax.set_ylabel("Survival probability")
    ax.legend(loc="upper right", frameon=False)
    logrank_p = (at_risk or {}).get("logrank_p")
    if logrank_p is not None:
        ax.text(
            0.98,
            0.62,
            f"Log-rank {_fmt_p(logrank_p)}",
            transform=ax.transAxes,
            ha="right",
            va="top",
            fontsize=7,
        )

    if at_risk and axr is not None:
        times = at_risk["times"]
        counts = at_risk["counts"]
        group_names = list(counts.keys())
        axr.set_xlim(ax.get_xlim())
        axr.set_ylim(-0.5, len(group_names) - 0.5)
        axr.set_yticks(range(len(group_names)), group_names)
        axr.set_xticks(times, [f"{t:.0f}" for t in times])
        axr.set_xlabel("Number at risk")
        axr.tick_params(axis="x", length=0, pad=2)
        axr.tick_params(axis="y", length=0, pad=2)
        for gi, g in enumerate(group_names):
            for ti, c in enumerate(counts[g]):
                axr.text(times[ti], gi, str(c), ha="center", va="center", fontsize=7)
        for spine in axr.spines.values():
            spine.set_visible(False)
        axr.grid(False)
        # 顶部一条细线分隔
        axr.axhline(len(group_names) - 0.5, color="black", lw=0.6)

    legend = (
        f"Kaplan–Meier survival curves stratified by median predicted risk ({km_model}). "
        "Shaded bands indicate 95% confidence intervals; the table below reports the "
        "number of patients at risk at each time point."
    )
    if logrank_p is not None:
        legend += f" Log-rank test {_fmt_p(logrank_p)}."
    return fig, legend


def _render_forest_generic(
    categories: list[str],
    lows: list[float],
    highs: list[float],
    points: list[float],
    x_label: str,
    log_scale: bool,
    ref_line: float | None,
) -> tuple[Any, str]:
    fig, ax = plt.subplots(figsize=(SINGLE_COL_IN, max(2.2, 0.32 * len(categories) + 1.0)))
    y = np.arange(len(categories))
    pts = np.asarray(points, dtype=float)
    ax.errorbar(
        pts,
        y,
        xerr=[pts - np.asarray(lows, dtype=float), np.asarray(highs, dtype=float) - pts],
        fmt="s",
        ms=4,
        capsize=3,
        lw=1.0,
        color=PALETTE[0],
        ecolor=PALETTE[0],
    )
    if ref_line is not None:
        ax.axvline(ref_line, ls="--", color="grey", lw=0.8)
    if log_scale:
        ax.set_xscale("log")
    ax.set_yticks(y, categories)
    ax.invert_yaxis()
    ax.set_xlabel(x_label)
    # 右侧数值列：点估计 (95% CI)，用轴坐标系定位在轴外，constrained_layout 自动留白
    ax.text(
        1.02,
        1.0,
        "Estimate (95% CI)",
        transform=ax.transAxes,
        ha="left",
        va="bottom",
        fontsize=6.5,
        fontweight="bold",
    )
    for yi, (lo, hi, pt) in enumerate(zip(lows, highs, points, strict=True)):
        ax.text(
            1.02,
            yi,
            f"{pt:.3f} ({lo:.3f}–{hi:.3f})",
            transform=ax.get_yaxis_transform(),
            ha="left",
            va="center",
            fontsize=6.5,
        )
    legend = (
        "Forest plot. Squares indicate point estimates; horizontal bars denote 95% confidence "
        "intervals; the dashed line marks the null value. "
        "Numeric estimates are listed on the right."
    )
    return fig, legend


def _render_cindex_forest(data: dict[str, Any]) -> tuple[Any, str]:
    rows = list(data.get("rows") or [])
    if not rows:
        raise ValueError("no c-index rows")
    return _render_forest_generic(
        [str(r["model_key"]) for r in rows],
        [float(r["ci_lower"]) for r in rows],
        [float(r["ci_upper"]) for r in rows],
        [float(r["c_index"]) for r in rows],
        "Concordance index (C-index)",
        False,
        0.5,
    )


def _render_hr_forest(data: dict[str, Any]) -> list[tuple[Any, str]]:
    """HR 森林图：每个模型单独一张（修复原版只取首个模型的缺陷）。"""
    out = []
    for m in data.get("models") or []:
        rows = list(m.get("rows") or [])
        if not rows:
            continue
        fig, legend = _render_forest_generic(
            [str(r["feature"]) for r in rows],
            [float(r["ci_lower"]) for r in rows],
            [float(r["ci_upper"]) for r in rows],
            [float(r["hr"]) for r in rows],
            "Hazard ratio (log scale)",
            True,
            1.0,
        )
        fig.axes[0].set_title(f"{m['model_key']}", loc="left", fontsize=8)
        out.append((fig, f"Hazard ratios from {m['model_key']}. " + legend))
    return out


def _render_feature_importance(data: dict[str, Any]) -> tuple[Any, str]:
    features = [str(f) for f in data.get("features") or []]
    series = _series(data)
    if not features or not series:
        raise ValueError("no importance data")
    fig, ax = plt.subplots(figsize=(SINGLE_COL_IN, max(2.0, 0.28 * len(features) + 0.8)))
    y = np.arange(len(features))
    width = 0.8 / len(series)
    for i, s in enumerate(series):
        ax.barh(
            y + i * width,
            s["values"],
            height=width * 0.9,
            color=PALETTE[i % len(PALETTE)],
            label=str(s["model_key"]),
        )
    ax.set_yticks(y + width * (len(series) - 1) / 2, features)
    ax.invert_yaxis()
    ax.set_xlim(0, 1)
    ax.set_xlabel("Normalized importance")
    ax.legend(loc="lower right", frameon=False)
    legend = (
        "Feature importance (normalized to [0, 1] per model). Higher values indicate stronger "
        "contribution to the model's predictions."
    )
    return fig, legend


def _render_scatter(data: dict[str, Any]) -> tuple[Any, str]:
    series = _require_series(data, "figure")
    fig, ax = plt.subplots(figsize=(SINGLE_COL_IN, SINGLE_COL_IN))
    all_vals: list[float] = []
    for i, s in enumerate(series):
        color = PALETTE[i % len(PALETTE)]
        all_vals += list(s["y_true"]) + list(s["y_pred"])
        rmse = s.get("rmse")
        label = f"{s['model_key']} (RMSE = {rmse:.3f})" if rmse is not None else s["model_key"]
        ax.scatter(s["y_true"], s["y_pred"], s=6, alpha=0.5, color=color, label=label, lw=0)
    lo, hi = min(all_vals), max(all_vals)
    pad = (hi - lo) * 0.05
    ax.plot(
        [lo - pad, hi + pad], [lo - pad, hi + pad], ls="--", color="grey", lw=0.8, label="Identity"
    )
    ax.set_xlabel("Observed value")
    ax.set_ylabel("Predicted value")
    ax.legend(loc="upper left", frameon=False)
    legend = (
        "Predicted versus observed values from cross-validation. Points on the diagonal "
        "indicate perfect agreement; RMSE is the cross-validated mean."
    )
    return fig, legend


def _render_residual(data: dict[str, Any]) -> tuple[Any, str]:
    series = _require_series(data, "residual_plot")
    fig, ax = plt.subplots(figsize=(SINGLE_COL_IN, SINGLE_COL_IN * 0.8))
    for i, s in enumerate(series):
        color = PALETTE[i % len(PALETTE)]
        ax.scatter(
            s["fitted"], s["residuals"], s=6, alpha=0.5, color=color, label=s["model_key"], lw=0
        )
    ax.axhline(0, ls="--", color="grey", lw=0.8)
    ax.set_xlabel("Fitted value")
    ax.set_ylabel("Residual")
    ax.legend(loc="upper right", frameon=False)
    legend = (
        "Residual versus fitted plots. Residuals should scatter randomly around zero without "
        "systematic patterns; funnelling suggests heteroscedasticity."
    )
    return fig, legend


# --------------------------------------------------------------------------- #
# 组间比较图（T-FEAT；Love plot / 结局森林图 / 分布图 / 亚组森林图）           #
# --------------------------------------------------------------------------- #


def _render_love_plot(data: dict[str, Any]) -> tuple[Any, str]:
    """Fig-B1：基线变量标准化均数差（SMD）Love plot；|SMD|>0.1 标红。"""
    rows = list(data.get("rows") or [])
    if not rows:
        raise ValueError("love_plot: no rows")
    rows = sorted(rows, key=lambda r: abs(r.get("smd") or 0.0))
    names = [str(r["variable"]) for r in rows]
    vals = [float(r["smd"]) if r.get("smd") is not None else 0.0 for r in rows]
    fig, ax = plt.subplots(figsize=(SINGLE_COL_IN, max(2.2, 0.3 * len(rows) + 0.8)))
    colors = [PALETTE[1] if abs(v) > 0.1 else PALETTE[0] for v in vals]
    y = np.arange(len(rows))
    ax.barh(y, vals, color=colors, height=0.65)
    ax.axvline(0.1, ls="--", color="grey", lw=0.8)
    ax.axvline(-0.1, ls="--", color="grey", lw=0.8)
    ax.set_yticks(y, names)
    ax.set_xlabel("Standardized mean difference (SMD)")
    ax.set_title(f"Baseline balance by group — {data.get('group_col', '')}", loc="left", fontsize=8)
    for yi, v in zip(y, vals, strict=True):
        ax.text(
            v + (0.01 if v >= 0 else -0.01),
            yi,
            f"{v:.2f}",
            va="center",
            ha="left" if v >= 0 else "right",
            fontsize=6.5,
        )
    legend = (
        f"Love plot of standardized mean differences (SMD) for baseline covariates between "
        f"{', '.join(data.get('group_levels') or ['groups'])}. Dashed lines mark the ±0.1 "
        "equivalence bounds; bars in red indicate imbalance (|SMD| > 0.1)."
    )
    return fig, legend


def _render_outcome_forest(data: dict[str, Any]) -> tuple[Any, str]:
    """Fig-B2：每个结局的调整效应 + 95% CI（一图汇总；无调整则用未调整效应）。"""
    rows = list(data.get("rows") or [])
    rows = [r for r in rows if r.get("effect") is not None and r.get("ci_lower") is not None]
    if not rows:
        raise ValueError("outcome_forest: no rows with CI")
    names = [str(r["column"]) for r in rows]
    pts = [float(r["effect"]) for r in rows]
    los = [float(r["ci_lower"]) for r in rows]
    his = [float(r["ci_upper"]) for r in rows]
    log_scale = bool(data.get("log_scale"))
    fig, ax = plt.subplots(figsize=(DOUBLE_COL_IN * 0.75, max(2.0, 0.4 * len(rows) + 0.9)))
    y = np.arange(len(rows))
    pts_a, los_a, his_a = (np.asarray(pts), np.asarray(los), np.asarray(his))
    ax.errorbar(
        pts_a,
        y,
        xerr=[pts_a - los_a, his_a - pts_a],
        fmt="s",
        ms=4,
        capsize=3,
        lw=1.0,
        color=PALETTE[0],
        ecolor=PALETTE[0],
    )
    ax.axvline(1.0 if log_scale else 0.0, ls="--", color="grey", lw=0.8)
    if log_scale:
        ax.set_xscale("log")
    ax.set_yticks(y, names)
    ax.invert_yaxis()
    ax.set_xlabel(data.get("x_label") or "Adjusted effect (95% CI)")
    ax.set_title(data.get("title") or "Outcomes", loc="left", fontsize=8)
    ax.text(
        1.02,
        1.0,
        "Effect (95% CI)",
        transform=ax.transAxes,
        ha="left",
        va="bottom",
        fontsize=6.5,
        fontweight="bold",
    )
    for yi, (lo, hi, pt) in enumerate(zip(los, his, pts, strict=True)):
        ax.text(
            1.02,
            yi,
            f"{pt:.2f} ({lo:.2f}–{hi:.2f})",
            transform=ax.get_yaxis_transform(),
            ha="left",
            va="center",
            fontsize=6.5,
        )
    legend = (
        "Forest plot of group effect on each outcome (adjusted where available, otherwise "
        "unadjusted) with 95% confidence intervals; the dashed line marks the null value."
    )
    return fig, legend


def _render_outcome_distribution(data: dict[str, Any]) -> tuple[Any, str]:
    """Fig-B3：每个结局的分组箱线 + 散点（多面板）。"""
    panels = list(data.get("panels") or [])
    if not panels:
        raise ValueError("outcome_distribution: no panels")
    n = len(panels)
    ncol = 2 if n > 1 else 1
    nrow = int(np.ceil(n / ncol))
    fig, axes = plt.subplots(
        nrow,
        ncol,
        figsize=(DOUBLE_COL_IN if n > 1 else SINGLE_COL_IN, 2.6 * nrow),
        layout="constrained",
        squeeze=False,
    )
    group_levels = data.get("group_levels") or []
    for idx, p in enumerate(panels):
        ax = axes[idx // ncol][idx % ncol]
        groups = p.get("groups") or []
        for gi, g in enumerate(groups):
            vals = np.asarray(g.get("values") or [], dtype=float)
            if len(vals) == 0:
                continue
            color = PALETTE[gi % len(PALETTE)]
            ax.boxplot(
                [vals],
                positions=[gi],
                widths=0.5,
                showfliers=False,
                medianprops={"color": color, "lw": 1.2},
                boxprops={"color": color},
                whiskerprops={"color": color},
                capprops={"color": color},
            )
            rng = np.random.default_rng(0)
            ax.scatter(
                gi + rng.normal(0, 0.06, len(vals)), vals, s=5, alpha=0.35, color=color, lw=0
            )
        ax.set_xticks(range(len(groups)), [str(g.get("label")) for g in groups])
        ax.set_ylabel(p.get("y_label") or str(p.get("column")))
        ax.set_title(str(p.get("column")), loc="left", fontsize=7.5)
    for idx in range(n, nrow * ncol):
        axes[idx // ncol][idx % ncol].set_visible(False)
    legend = (
        f"Distribution of each outcome by study group ({', '.join(group_levels)}). Boxes show "
        "median and interquartile range; points are individual patients (jittered)."
    )
    return fig, legend


def _render_subgroup_forest(data: dict[str, Any]) -> tuple[Any, str]:
    """Fig-B4：亚组内效应 + 95% CI + 交互 p。"""
    rows = list(data.get("rows") or [])
    rows = [r for r in rows if r.get("effect") is not None and r.get("ci_lower") is not None]
    if not rows:
        raise ValueError("subgroup_forest: no rows")
    labels = [
        f"{r['variable']} = {r['level']}" + (f"  [{r['outcome']}]" if r.get("outcome") else "")
        for r in rows
    ]
    pts = np.asarray([float(r["effect"]) for r in rows])
    los = np.asarray([float(r["ci_lower"]) for r in rows])
    his = np.asarray([float(r["ci_upper"]) for r in rows])
    log_scale = bool(data.get("log_scale"))
    fig, ax = plt.subplots(figsize=(SINGLE_COL_IN, max(2.2, 0.4 * len(rows) + 1.0)))
    y = np.arange(len(rows))
    ax.errorbar(
        pts,
        y,
        xerr=[pts - los, his - pts],
        fmt="o",
        ms=3.5,
        capsize=3,
        lw=1.0,
        color=PALETTE[0],
        ecolor=PALETTE[0],
    )
    ax.axvline(1.0 if log_scale else 0.0, ls="--", color="grey", lw=0.8)
    if log_scale:
        ax.set_xscale("log")
    ax.set_yticks(y, labels)
    ax.invert_yaxis()
    ax.set_xlabel(data.get("x_label") or "Effect (95% CI)")
    ax.set_title(data.get("title") or "Subgroup analysis", loc="left", fontsize=8)
    for yi, (lo, hi, pt, r) in enumerate(zip(los, his, pts, rows, strict=True)):
        ip = r.get("interaction_p")
        tag = f"  p_int={ip:.2f}" if isinstance(ip, float) else ""
        ax.text(
            1.02,
            yi,
            f"{pt:.2f} ({lo:.2f}–{hi:.2f}){tag}",
            transform=ax.get_yaxis_transform(),
            ha="left",
            va="center",
            fontsize=6,
        )
    legend = (
        "Subgroup analysis of the primary outcome. Points are within-subgroup effects with "
        "95% confidence intervals; p_int is the group-by-subgroup interaction p-value. "
        "Subgroup analyses are exploratory and not corrected for multiplicity."
    )
    return fig, legend


# --------------------------------------------------------------------------- #
# 公共入口                                                                     #
# --------------------------------------------------------------------------- #

_KIND_TITLES: dict[str, tuple[str, str, str]] = {
    # kind -> (中文名, 英文名, 文件名词)
    "roc": ("ROC 曲线", "ROC curves", "ROC"),
    "pr_curve": ("精确率-召回率曲线", "Precision-recall curves", "PR_curve"),
    "calibration": ("校准曲线", "Calibration curves", "Calibration"),
    "dca": ("决策曲线", "Decision curve analysis", "DCA"),
    "confusion_matrix": ("混淆矩阵", "Confusion matrix", "Confusion"),
    "km": ("Kaplan-Meier 生存曲线", "Kaplan-Meier survival curves", "KM"),
    "cindex_forest": ("C-index 森林图", "C-index forest plot", "Cindex_forest"),
    "hr_forest": ("风险比森林图", "Hazard ratio forest plot", "HR_forest"),
    "feature_importance": ("特征重要性", "Feature importance", "Feature_importance"),
    "prediction_scatter": ("预测值-观测值散点图", "Predicted vs observed", "Pred_obs_scatter"),
    "residual_plot": ("残差图", "Residual plot", "Residuals"),
    # 组间比较（T-FEAT）
    "love_plot": ("基线均衡性 Love 图", "Love plot of baseline balance", "Love_plot"),
    "outcome_forest": ("结局效应森林图", "Outcome effect forest plot", "Outcome_forest"),
    "outcome_distribution": (
        "结局分组分布图",
        "Outcome distribution by group",
        "Outcome_distribution",
    ),
    "subgroup_forest": ("亚组分析森林图", "Subgroup forest plot", "Subgroup_forest"),
}

# 内置模型的显示名（图例/森林图里的 model_key 或中文 name → 英文）。
# 平台自己生成的文案不靠变量名翻译表，而是走这张权威表；用户自定义变量仍走 label_map。
_MODEL_NAME_EN: dict[str, str] = {
    "逻辑回归": "Logistic regression",
    "逻辑斯蒂回归": "Logistic regression",
    "随机森林": "Random forest",
    "支持向量机": "Support vector machine",
    "梯度提升": "Gradient boosting",
    "极端梯度提升": "Extreme gradient boosting",
    "LightGBM": "LightGBM",
    "XGBoost": "XGBoost",
    "CatBoost": "CatBoost",
    "弹性网络": "Elastic net",
    "Lasso": "Lasso",
    "岭回归": "Ridge regression",
    "Cox": "Cox",
    "Cox比例风险": "Cox proportional hazards",
    "随机生存森林": "Random survival forest",
    "梯度提升生存": "Gradient boosting survival",
    "Kaplan-Meier": "Kaplan-Meier",
    "K-M": "Kaplan-Meier",
    "深度生存": "DeepSurv",
    "泊松回归": "Poisson regression",
    "负二项回归": "Negative binomial",
    "广义可加模型": "Generalized additive model",
    "广义估计方程": "Generalized estimating equations",
    "分布滞后非线性": "Distributed lag non-linear",
}

# 期刊图序的惯例顺序：组间比较图在前（研究主结论），预测模型诊断图在后
_PREFERRED_ORDER = [
    "love_plot",
    "outcome_forest",
    "outcome_distribution",
    "subgroup_forest",
    "km",
    "roc",
    "pr_curve",
    "calibration",
    "dca",
    "cindex_forest",
    "hr_forest",
    "confusion_matrix",
    "feature_importance",
    "prediction_scatter",
    "residual_plot",
]


@contextmanager
def _journal_style(style: str) -> Iterator[None]:
    """在 with 块内临时切换版面宽度与字号（模块级 SINGLE/DOUBLE_COL_IN 被各 figsize 直接读取）。

    非线程安全：width 常量是模块全局，并发的两次 render_figures 若用不同 style 会互相干扰。
    worker 以 --pool=solo / prefetch=1 串行执行报告任务，当前不会并发；若改为并发需改为参数传递。
    """
    global SINGLE_COL_IN, DOUBLE_COL_IN
    preset = JOURNAL_STYLES.get(style)
    if preset is None:
        raise ValueError(f"未知期刊样式 {style!r}，可选：{', '.join(JOURNAL_STYLES)}")
    scale = float(preset["font_pt"]) / _FONT_BASE_PT
    rc_override = {k: float(_RC[k]) * scale for k in _FONT_SIZE_KEYS} if scale != 1.0 else {}
    saved = (SINGLE_COL_IN, DOUBLE_COL_IN)
    SINGLE_COL_IN, DOUBLE_COL_IN = float(preset["single_in"]), float(preset["double_in"])
    try:
        with plt.rc_context(rc_override):  # type: ignore[arg-type]
            yield
    finally:
        SINGLE_COL_IN, DOUBLE_COL_IN = saved


def render_figures(
    charts: list[dict[str, Any]],
    *,
    formats: tuple[str, ...] = ("png", "svg"),
    label_map: dict[str, str] | None = None,
    style: str = DEFAULT_STYLE,
) -> list[PublicationFigure]:
    """把一批 ChartAsset 渲染为期刊级图集（按惯例排序，自动编号 Fig1…）。

    期刊样式通过 ``plt.rc_context`` 作用域化，渲染结束后还原全局 rcParams，
    不影响同进程的报告 PNG 渲染（chart_png 使用 Noto Sans CJK 优先）。

    ``formats``：SUPPORTED_FORMATS 子集（png/svg/pdf/eps/tiff）；``label_map``：
    中文标签 → 英文（投英文期刊用），只改显示不改数据。``style``：JOURNAL_STYLES 的键，
    决定版面宽度与字号（不同期刊的栏宽不同：通用 90 mm、中华系列 75 mm、Oxford 85 mm）。
    """
    with _journal_style(style), plt.rc_context(_RC):  # type: ignore[arg-type]
        return _render_figures_inner(charts, formats=formats, label_map=label_map)


def _render_figures_inner(
    charts: list[dict[str, Any]],
    *,
    formats: tuple[str, ...] = ("png", "svg"),
    label_map: dict[str, str] | None = None,
) -> list[PublicationFigure]:
    if label_map:
        # 英文模式：用户的 label_map 优先；模型显示名由平台权威表兜底（不依赖变量名翻译）
        merged = {**_MODEL_NAME_EN, **label_map}
        charts = [_translate_chart(c, merged) for c in charts]
    lang = "en" if label_map else "zh"
    by_kind: dict[str, list[dict[str, Any]]] = {}
    for c in charts:
        by_kind.setdefault(c.get("kind", ""), []).append(c)
    ordered_kinds = [k for k in _PREFERRED_ORDER if k in by_kind]
    ordered_kinds += [k for k in by_kind if k not in _PREFERRED_ORDER]

    figures: list[PublicationFigure] = []
    for kind in ordered_kinds:
        for chart in by_kind[kind]:
            data = chart.get("data") or {}
            rendered: list[tuple[Any, str, float]] = []
            try:
                if kind == "roc":
                    f, lg = _render_roc(data)
                    rendered = [(f, lg, SINGLE_COL_IN)]
                elif kind == "pr_curve":
                    f, lg = _render_pr(data)
                    rendered = [(f, lg, SINGLE_COL_IN)]
                elif kind == "calibration":
                    f, lg = _render_calibration(data)
                    rendered = [(f, lg, SINGLE_COL_IN)]
                elif kind == "dca":
                    f, lg = _render_dca(data)
                    rendered = [(f, lg, SINGLE_COL_IN)]
                elif kind == "confusion_matrix":
                    f, lg = _render_confusion(data)
                    # 宽度跟随预设（每个模型一张子图占单栏的一半）：此前硬编码 2.2 in/模型，
                    # 不受期刊样式控制，中华系列预设下仍输出 112 mm（超过半栏 75 mm）。
                    n_m = max(1, len(data.get("models") or []))
                    rendered = [(f, lg, min(DOUBLE_COL_IN, 0.5 * SINGLE_COL_IN * n_m))]
                elif kind == "km":
                    f, lg = _render_km(data)
                    w = DOUBLE_COL_IN if data.get("at_risk") else SINGLE_COL_IN
                    rendered = [(f, lg, w)]
                elif kind == "cindex_forest":
                    f, lg = _render_cindex_forest(data)
                    rendered = [(f, lg, SINGLE_COL_IN)]
                elif kind == "hr_forest":
                    for f, lg in _render_hr_forest(data):
                        rendered.append((f, lg, SINGLE_COL_IN))
                elif kind == "feature_importance":
                    f, lg = _render_feature_importance(data)
                    rendered = [(f, lg, SINGLE_COL_IN)]
                elif kind == "prediction_scatter":
                    f, lg = _render_scatter(data)
                    rendered = [(f, lg, SINGLE_COL_IN)]
                elif kind == "residual_plot":
                    f, lg = _render_residual(data)
                    rendered = [(f, lg, SINGLE_COL_IN)]
                elif kind == "love_plot":
                    f, lg = _render_love_plot(data)
                    rendered = [(f, lg, SINGLE_COL_IN)]
                elif kind == "outcome_forest":
                    f, lg = _render_outcome_forest(data)
                    rendered = [(f, lg, DOUBLE_COL_IN * 0.75)]
                elif kind == "outcome_distribution":
                    f, lg = _render_outcome_distribution(data)
                    w = DOUBLE_COL_IN if len(data.get("panels") or []) > 1 else SINGLE_COL_IN
                    rendered = [(f, lg, w)]
                elif kind == "subgroup_forest":
                    f, lg = _render_subgroup_forest(data)
                    rendered = [(f, lg, SINGLE_COL_IN)]
            except Exception:
                for f, _, _ in rendered:
                    plt.close(f)
                continue  # 单图失败不阻断整包（docs/10 §5）
            for f, lg, width in rendered:
                saved = _save(f, formats)
                zh_title, en_title, file_stem = _KIND_TITLES.get(kind, (kind, kind, kind))
                # 标题按语言取平台权威表。英文模式一律用 en_title：chart.title 是引擎生成的
                # 中文固定文案（如"ROC 曲线对比"），不在变量名翻译表里，走翻译会残留中文
                # （真实数据 2027-01-02 抓到：英文图包里 6 个标题全是中文）。
                # 中文模式保留引擎给的更具体标题，回退到权威表。
                engine_title = str(chart.get("title") or "").strip()
                title_out = en_title if lang == "en" else (engine_title or zh_title)
                figures.append(
                    PublicationFigure(
                        figure_id="",  # 稍后统一编号
                        kind=kind,
                        title_zh=title_out,
                        legend_zh=lg,
                        png=saved.get("png", b""),
                        svg=saved.get("svg", b""),
                        width_in=width,
                        extra={"file_stem": file_stem, "label_lang": lang},
                        pdf=saved.get("pdf"),
                        eps=saved.get("eps"),
                        tiff=saved.get("tiff"),
                    )
                )
    for idx, fig in enumerate(figures, start=1):
        fig.figure_id = f"Fig{idx}"
    return figures


def build_legends_markdown(
    figures: list[PublicationFigure],
    *,
    task_type: str,
    label_lang: str = "zh",
) -> str:
    """生成 legends.md：按图序列出图注，供论文 Legends 直接取用。

    每张图的语言以渲染时为准（``extra["label_lang"]``，英文映射模式下图内标题与
    图注均已被翻译）；``label_lang`` 参数用于整体标题。此前把图注一律标为
    "English legend" 而内容是中文，投英文期刊时复制即错。
    """
    lang_name = "English" if label_lang == "en" else "中文"
    lines = [f"# Figure Legends ({task_type}, {lang_name})", ""]
    for f in figures:
        stem = f.extra.get("file_stem", f.kind)
        fig_lang = "English" if f.extra.get("label_lang") == "en" else "中文"
        lines.append(f"## {f.figure_id}. {f.title_zh}")
        lines.append("")
        width_note = f"{f.width_in:.1f} in 宽，300 dpi"
        files = [f"`{f.figure_id}_{stem}.png`", "`.svg`"]
        for fmt in ("pdf", "eps", "tiff"):
            if getattr(f, fmt, None):
                files.append(f"`.{f.extension_for(fmt)}`")
        lines.append(f"- 文件：{' / '.join(files)}（{width_note}）")
        lines.append(f"- Legend ({fig_lang}): {f.legend_zh}")
        lines.append("")
    return "\n".join(lines)
