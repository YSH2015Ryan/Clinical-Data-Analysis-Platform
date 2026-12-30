"""报告服务（docs/10 §4；冻结契约 docs/14 /reports、/analysis-runs/{id}/reports）。

创建：校验 run 归属与 COMPLETED 状态 → 落库 PENDING → 返回（worker 异步渲染）；
下载：READY → 直接读取报告内容；PENDING → REPORT_NOT_READY。
"""

import uuid
from functools import partial
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, not_found
from app.models.entities import Report
from app.schemas.auth import CurrentUser
from app.schemas.report import ReportCreate
from app.services.analysis import get_run
from app.services.storage import key_from_uri, storage_from_settings


async def create_report(db: AsyncSession, user: CurrentUser, body: ReportCreate) -> Report:
    run = await get_run(db, user, body.run_id)  # 归属校验复用分析服务
    if run.status != "COMPLETED":
        raise AppError(
            "INVALID_RUN_STATE", 400, f"运行状态 {run.status} 不可生成报告（须 COMPLETED）"
        )
    # T-FIX：PDF 渲染依赖缺失时提前 400，而不是排队后异步失败。
    # 放在状态校验之后：业务状态错误（INVALID_RUN_STATE）应优先于环境能力错误。
    if body.format == "pdf":
        from app.engines.reporting.pdf import pdf_available

        if not pdf_available():
            raise AppError(
                "PDF_UNAVAILABLE",
                400,
                "当前部署缺少 PDF 渲染依赖（Pango/GLib），请选择 HTML/Word/Markdown 格式，"
                "或联系管理员安装 WeasyPrint 原生依赖。",
            )
    report = Report(
        run_id=run.id, format=body.format, template_key=body.template_key, created_by=user.id
    )
    db.add(report)
    await db.flush()
    return report


async def list_run_reports(db: AsyncSession, user: CurrentUser, run_id: uuid.UUID) -> list[Report]:
    await get_run(db, user, run_id)  # 归属校验
    return list(
        (
            await db.execute(
                select(Report).where(Report.run_id == run_id).order_by(Report.created_at.desc())
            )
        )
        .scalars()
        .all()
    )


async def get_report(db: AsyncSession, user: CurrentUser, report_id: uuid.UUID) -> Report:
    report = (await db.execute(select(Report).where(Report.id == report_id))).scalar_one_or_none()
    if report is None:
        raise not_found("report", str(report_id))
    await get_run(db, user, report.run_id)  # 经 run → project 归属校验
    return report


async def get_download_url(db: AsyncSession, user: CurrentUser, report_id: uuid.UUID) -> str:
    report = await get_report(db, user, report_id)
    if report.status != "READY" or not report.storage_uri:
        raise AppError("REPORT_NOT_READY", 400, "报告仍在生成中，不可下载")
    return storage_from_settings().presign_download(key_from_uri(str(report.storage_uri)))


_REPORT_CONTENT_TYPES = {
    "html": "text/html; charset=utf-8",
    "pdf": "application/pdf",
    "markdown": "text/markdown; charset=utf-8",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}


async def get_report_content(
    db: AsyncSession, user: CurrentUser, report_id: uuid.UUID
) -> tuple[bytes, str, str]:
    """Read a ready report from storage after applying ownership checks."""
    report = await get_report(db, user, report_id)
    if report.status != "READY":
        raise AppError("REPORT_NOT_READY", 400, "报告仍在生成中，不可下载")
    if not report.storage_uri:
        raise AppError("REPORT_UNAVAILABLE", 404, "报告文件暂不可用，请稍后重试")

    try:
        storage = storage_from_settings()
        key = key_from_uri(str(report.storage_uri))
        if not storage.exists(key):
            raise AppError("REPORT_UNAVAILABLE", 404, "报告文件暂不可用，请稍后重试")
        content = storage.get(key)
    except AppError:
        raise
    except Exception as exc:
        raise AppError("REPORT_UNAVAILABLE", 404, "报告文件暂不可用，请稍后重试") from exc

    content_type = _REPORT_CONTENT_TYPES.get(report.format, "application/octet-stream")
    return content, content_type, f"report.{report.format}"


def _zip_figures(charts: list[dict[str, Any]], *, task_type: str) -> bytes:
    """同步：ChartAsset 列表 → zip 字节（PNG+SVG+legends.md+原始 JSON）。"""
    import io
    import json
    import zipfile

    from app.engines.reporting.chart_publication import (
        build_legends_markdown,
        render_figures,
    )

    figures = render_figures(charts)
    if not figures:
        raise AppError("FIGURE_RENDER_FAILED", 500, "图表渲染失败，请查看 worker 日志")

    buf = io.BytesIO()
    seen: dict[str, int] = {}
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for fig in figures:
            stem = fig.extra.get("file_stem", fig.kind)
            name = f"{fig.figure_id}_{stem}"
            # 同 kind 多张（如每模型一张 HR 森林图）加后缀避免覆盖
            if name in seen:
                seen[name] += 1
                name = f"{name}_{seen[name]}"
            else:
                seen[name] = 0
            zf.writestr(f"figures/{name}.png", fig.png)
            zf.writestr(f"figures/{name}.svg", fig.svg)
        zf.writestr("legends.md", build_legends_markdown(figures, task_type=task_type))
        # 附上原始 ChartAsset JSON，供复现/二次绘图
        zf.writestr("chart_assets.json", json.dumps(charts, ensure_ascii=False, indent=2))
    return buf.getvalue()


async def build_figures_zip(db: AsyncSession, user: CurrentUser, run_id: uuid.UUID) -> bytes:
    """期刊级图包（T-FEAT）：run 的全部 ChartAsset → 300 dpi PNG + SVG + legends.md。

    DB 读取在 async 侧完成，matplotlib 渲染放线程池避免阻塞事件循环。
    """
    from anyio import to_thread

    from app.services.analysis import get_comparison

    comparison = await get_comparison(db, user, run_id)
    charts = list(comparison.get("charts") or [])
    if not charts:
        raise AppError("NO_FIGURES", 400, "该运行尚无可渲染的图表（需 COMPLETED 且 compare 完成）")
    run = await get_run(db, user, run_id)
    return await to_thread.run_sync(partial(_zip_figures, task_type=str(run.task_type)), charts)
