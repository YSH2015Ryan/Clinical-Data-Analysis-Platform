"""HTML → PDF（docs/10 §3 渲染管线：HTML 主产物派生 PDF）。

WeasyPrint 依赖系统 pango/gdk-pixbuf（Dockerfile base 阶段安装）；
中文字体 Noto Sans CJK 打包进镜像（docs/10 §5 无缺字），模板 CSS
font-family 已声明 "Noto Sans CJK SC"，fontconfig 自动命中。

T-FIX：weasyprint 改为延迟导入。此前模块顶层 `import weasyprint` 在缺少
Pango/GLib 原生库的宿主（如未装 GTK 的 Windows）会让整个 FastAPI 进程
在 import 阶段崩溃——一个可选的 PDF 渲染依赖不应阻断全部 API。
现在只有真正调用 html_to_pdf 时才导入，失败抛出带说明的 PdfUnavailableError，
由 report_tasks 捕获后写入 report.error。
"""

from typing import Any, cast


class PdfUnavailableError(RuntimeError):
    """PDF 渲染不可用（缺少 WeasyPrint 或其原生依赖）。"""


_WEASYPRINT: Any = None
_IMPORT_ERROR: str | None = None
_TRIED = False


def _load_weasyprint() -> Any:
    global _WEASYPRINT, _IMPORT_ERROR, _TRIED
    if _TRIED:
        if _WEASYPRINT is None:
            raise PdfUnavailableError(_IMPORT_ERROR or "weasyprint 不可用")
        return _WEASYPRINT
    _TRIED = True
    try:
        import weasyprint  # 延迟导入：见模块 docstring

        _WEASYPRINT = weasyprint
    except Exception as exc:  # OSError(缺原生库) / ImportError(未安装)
        _IMPORT_ERROR = (
            f"PDF 渲染不可用：weasyprint 导入失败（{type(exc).__name__}: {exc}）。"
            "Docker 部署请确认镜像已安装 libpango-1.0-0 libpangocairo-1.0-0 "
            "libgdk-pixbuf-2.0-0；本地开发请安装 GTK3 运行时。"
        )
        raise PdfUnavailableError(_IMPORT_ERROR) from exc
    return _WEASYPRINT


def pdf_available() -> bool:
    """PDF 渲染是否可用（供报告创建端点提前判断，避免排队后失败）。"""
    try:
        _load_weasyprint()
        return True
    except PdfUnavailableError:
        return False


def html_to_pdf(html: str) -> bytes:
    """渲染 HTML 字符串为 PDF 字节（图片已 base64 内联，无外部资源）。"""
    wp = _load_weasyprint()
    return cast(bytes, wp.HTML(string=html).write_pdf())
