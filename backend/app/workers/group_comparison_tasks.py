"""组间比较任务（从 analysis_tasks 拆出，T-P2-2）。

Celery 任务名保持 ``app.workers.analysis_tasks.group_comparison_run`` 不变——
历史 run 的 celery_chain_id 与文档（docs/08 §3）都引用该名字。
"""

import uuid
from typing import Any

from sqlalchemy import delete

from app.core.logging import get_logger
from app.engines import parser
from app.models.entities import AnalysisRun, Comparison, Dataset, DatasetVersion
from app.services.storage import key_from_uri, storage_from_settings
from app.workers.celery_app import celery_app
from app.workers.db import get_sync_session_factory
from app.workers.storage_io import sanitize_for_jsonb

logger = get_logger(__name__)


def _func_now(db: Any) -> Any:
    from sqlalchemy import func
    from sqlalchemy import select as sa_select

    return db.execute(sa_select(func.now())).scalar_one()


def _auto_report(db: Any, run: AnalysisRun) -> None:
    """run 完成 → 自动入队 HTML 报告（复用 analysis_tasks 的实现，避免重复）。"""
    from app.workers.analysis_tasks import _auto_generate_html_report

    _auto_generate_html_report(db, run)


@celery_app.task(name="app.workers.analysis_tasks.group_comparison_run")
def group_comparison_run(run_id: str) -> None:
    """组间比较单任务：读原始数据 → run_group_comparison → 写 Comparison → COMPLETED → 自动报告。

    与预测任务不同，不需要 preprocess/CV chord；结果存入 Comparison 表的
    recommendation（group_comparison 结果体）与 comparison_charts（4 张图）。
    """
    factory = get_sync_session_factory()
    with factory() as db:
        run = db.get(AnalysisRun, uuid.UUID(run_id))
        if run is None or run.status in ("CANCELED", "FAILED"):
            return
        run.status = "MODELING"
        db.commit()
        try:
            version = db.get(DatasetVersion, run.dataset_version_id)
            dataset = db.get(Dataset, version.dataset_id) if version else None
            if version is None or dataset is None:
                raise ValueError("数据集版本不存在")
            storage = storage_from_settings()
            raw = storage.get(key_from_uri(version.storage_uri))
            df = parser.parse(raw, dataset.source_type).df

            from app.engines.group_comparison import run_group_comparison, to_chart_assets
            from app.engines.study_design import detect_study_design

            cfg = run.preprocess_config or {}
            design = detect_study_design(dataset.column_profile or [], df)
            group_col = (cfg.get("target") or {}).get("group_col") or design.group_col
            outcomes = cfg.get("outcomes") or design.outcomes
            baseline = cfg.get("baseline_cols") or design.baseline_cols
            if not group_col or not outcomes:
                raise ValueError("分组列或结局列为空，无法进行组间比较")

            result = run_group_comparison(df, group_col, outcomes, baseline)
            charts = to_chart_assets(result, df)
            db.execute(delete(Comparison).where(Comparison.run_id == run.id))
            db.add(
                Comparison(
                    run_id=run.id,
                    ranking=[],  # 组间比较无模型排名
                    recommendation=sanitize_for_jsonb(
                        {"design": "group_comparison", **result.to_dict()}
                    ),
                    comparison_charts=sanitize_for_jsonb(charts),
                )
            )
            run.task_detection = sanitize_for_jsonb(design.to_dict())
            run.status = "COMPLETED"
            run.finished_at = _func_now(db)
            db.commit()
            logger.info(
                "group_comparison_completed",
                run_id=run_id,
                group_col=group_col,
                n_outcomes=len(result.outcomes),
            )
            try:
                _auto_report(db, run)
            except Exception as exc:
                logger.error("auto_report_failed", run_id=run_id, error=str(exc))
        except Exception as exc:
            db.rollback()
            run = db.get(AnalysisRun, uuid.UUID(run_id))
            if run is not None:
                run.status = "FAILED"
                run.error = f"组间比较失败：{exc}"[:2000]
                db.commit()
            logger.error("group_comparison_failed", run_id=run_id, error=str(exc))


def dispatch_group_comparison(run_id: str) -> str:
    result = group_comparison_run.apply_async(args=[run_id])
    return str(result.id)
