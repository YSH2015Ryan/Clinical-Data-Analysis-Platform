"""报告端点（冻结契约 docs/14 §3 /reports；docs/10 §4 预览与下载）。

POST /reports → 202（落库 PENDING + dispatch generate_report）；
GET /analysis-runs/{run_id}/reports → 该运行的报告历史列表；
GET /reports/{report_id} → 报告详情（前端轮询状态用）；
GET /reports/{report_id}/download → 直接返回报告内容。
"""

import uuid
from datetime import datetime
from typing import Protocol

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, require_role
from app.core.errors import AppError
from app.db import get_db
from app.schemas.auth import CurrentUser
from app.schemas.report import ReportCreate, ReportOut
from app.services import audit as audit_service
from app.services import report as report_service
from app.workers.report_tasks import generate_report

router = APIRouter(tags=["reports"])


class _ReportLike(Protocol):
    """ORM Report 结构协议（api 层不直接 import models —— 分层纪律）。"""

    id: uuid.UUID
    run_id: uuid.UUID
    status: str
    format: str
    template_key: str
    created_at: datetime
    error: str | None


def _out(report: _ReportLike) -> ReportOut:
    return ReportOut(
        id=report.id,
        run_id=report.run_id,
        status=report.status,
        format=report.format,
        template_key=report.template_key,
        created_at=report.created_at,
        error=report.error,
    )


@router.post("/reports", status_code=202, response_model=ReportOut)
async def create_report(
    body: ReportCreate,
    user: CurrentUser = Depends(require_role("researcher")),
    db: AsyncSession = Depends(get_db),
) -> ReportOut:
    report = await report_service.create_report(db, user, body)
    await audit_service.record(
        db,
        "report.create",
        user_id=user.id,
        resource_type="report",
        resource_id=report.id,
        detail={"run_id": str(body.run_id), "format": body.format},
    )
    await db.commit()  # 先落库：worker 以独立会话读取 report 行
    try:
        generate_report.apply_async(args=[str(report.id)])
    except Exception as exc:
        report.status = "FAILED"
        await db.commit()
        raise AppError("TASK_DISPATCH_FAILED", 503, "报告任务暂时无法排队，请稍后重试") from exc
    return _out(report)


@router.get("/analysis-runs/{run_id}/reports", response_model=list[ReportOut])
async def list_run_reports(
    run_id: uuid.UUID,
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[ReportOut]:
    return [_out(r) for r in await report_service.list_run_reports(db, user, run_id)]


@router.get("/reports/{report_id}", response_model=ReportOut)
async def get_report(
    report_id: uuid.UUID,
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ReportOut:
    return _out(await report_service.get_report(db, user, report_id))


@router.get("/reports/{report_id}/download")
async def download_report(
    report_id: uuid.UUID,
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Response:
    content, content_type, filename = await report_service.get_report_content(db, user, report_id)
    return Response(
        content=content,
        media_type=content_type,
        headers={"Content-Disposition": f'inline; filename="{filename}"'},
    )


@router.get("/analysis-runs/{run_id}/figures.zip")
async def download_figures_zip(
    run_id: uuid.UUID,
    formats: str = Query(
        default="png,svg",
        description="逗号分隔：png,svg,pdf,eps,tiff（png/svg 始终包含）",
    ),
    lang: str = Query(default="zh", description="zh=原始标签；en=英文标签映射（投英文期刊）"),
    style: str = Query(
        default="generic",
        description="期刊样式预设：generic(90/180mm) / cma 中华系列(75/170mm) / oxford(85/170mm)",
    ),
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """期刊级图包（T-FEAT）：300 dpi PNG + SVG[+PDF/EPS/TIFF] + legends.md + chart_assets.json。

    ``?formats=pdf,tiff&lang=en`` → 附带矢量 PDF 和 300 dpi TIFF，标签换英文。
    ``&style=cma`` → 按《中华医学杂志》栏宽输出（半栏 75 mm / 通栏 170 mm）。
    """
    fmts = tuple(f.strip().lower() for f in formats.split(",") if f.strip())
    style_key = style.strip().lower() or "generic"
    payload = await report_service.build_figures_zip(
        db,
        user,
        run_id,
        formats=fmts,
        lang="en" if lang.lower().startswith("en") else "zh",
        style=style_key,
    )
    suffix = ("_en" if lang.lower().startswith("en") else "") + (
        "" if style_key == "generic" else f"_{style_key}"
    )
    return Response(
        content=payload,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="cdap_figures_{run_id}{suffix}.zip"'
        },
    )
