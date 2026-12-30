"""T-FIX：真实布局数据的端到端冒烟测试。

与 test_e2e_full_pipeline.py 的区别：这里的 fixture 复刻**真实临床采集表的形状**，
而不是理想化的扁平 CSV。每一个形状都对应一个曾在真实数据上导致主流程失败的 bug：

- 两级表头（首行合并单元格分组标题，第 2 行才是列名）→ parser RV301 blocker ×12
- 空表头尾列 → str(None) 命名为 'nan' → RV003 重复列名 blocker
- 带单位字符串（'72岁'）→ 需剥离后缀才能数值化
- 日期列混有无法解析的字符串 → pyarrow ArrowTypeError（Parquet）
- 预处理统计量含原生 datetime → JSONB 序列化失败
- 分组列 + 连续结局 → 必须路由到组间比较，而不是把分组当预测目标

走真实 worker 任务（eager）、真实 Parquet、真实 JSONB 落库。
"""

import io

import numpy as np
import pandas as pd
import pytest
import sqlalchemy as sa
from app.core.security import hash_password
from app.engines import parser
from app.models.entities import AnalysisRun, Comparison, Dataset, DatasetVersion, Project, User
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from tests.test_analysis_api import _auth
from tests.test_analysis_api import worker_sync_db as _ws_impl

worker_sync_db = _ws_impl
API = "/api/v1"


def _cas_like_workbook(n: int = 120, seed: int = 0) -> bytes:
    """复刻真实 CAS 采集表布局：两级表头、带单位、混合日期、空尾列。"""
    rng = np.random.default_rng(seed)
    n_cols = 30
    # 第 1 行：合并单元格分组标题（只有 6 个非空，其余 None）
    group = [None] * n_cols
    for idx, name in (
        (0, "序号"),
        (10, "基础疾病"),
        (17, "术前评估"),
        (21, "术中资料"),
        (25, "术后康复"),
        (28, "术后并发症"),
    ):
        group[idx] = name
    # 第 2 行：真实列名（含换行、单位括注），尾列 2 个空
    header = [
        "序号",
        "入院日期",
        "手术日期",
        "出院日期",
        "入组分组\n(TRA/TFA)",
        "性别\n",
        "年龄\n",
        "BMI\n(kg/m²)",
        "吸烟史\n",
        "饮酒史\n",
        "高血压\n",
        "糖尿病\n",
        "高脂血症\n",
        "冠心病\n",
        "房颤\n",
        "既往脑卒中史\n",
        "头颈动脉狭窄程度\n(轻度/中度/重度)",
        "病变侧别\n(左/右/双侧)",
        "术前Barthel指数",
        "术前抗血小板药\n(是/否)",
        "手术时长\n(min)",
        "支架数量\n(枚)",
        "使用保护伞\n(是/否)",
        "术中并发症\n(有/无，注明)",
        "术后首次下床时间\n(h)",
        "术后住院天数\n(d)",
        "总住院天数\n(d)",
        "出院时Barthel指数",
        None,
        None,
    ]
    rows = [group, header]
    arm = rng.choice(["TRA", "TFA"], n)
    base = pd.Timestamp("2026-01-01")
    for i in range(n):
        adm = base + pd.Timedelta(days=int(i * 1.3))
        op = adm + pd.Timedelta(days=int(rng.integers(2, 8)))
        dis = op + pd.Timedelta(days=int(rng.integers(2, 10)))
        # 少量行故意混入无法解析的日期字符串（复刻真实数据的 RV302）
        dis_s = "2026/13/45" if i % 37 == 0 else dis.strftime("%Y-%m-%d")
        row = [None] * n_cols
        row[0] = i + 1
        row[1] = adm.strftime("%Y-%m-%d")
        row[2] = op.strftime("%Y-%m-%d")
        row[3] = dis_s
        row[4] = arm[i]
        row[5] = rng.choice(["男", "女"])
        row[6] = f"{int(rng.normal(66, 9))}岁"  # 带单位
        row[7] = round(float(rng.normal(24, 3)), 2)
        for j in range(8, 16):
            row[j] = rng.choice(["是", "否"])
        row[16] = rng.choice(["轻度", "中度", "重度"])
        row[17] = rng.choice(["左", "右", "双侧"])
        row[18] = int(rng.choice([80, 90, 95, 100]))
        row[19] = rng.choice(["是", "否"])
        row[20] = int(rng.normal(85, 20))
        row[21] = int(rng.choice([0, 1, 2]))
        row[22] = rng.choice(["是", "否"])
        row[23] = "无" if rng.random() > 0.03 else "有"
        row[24] = round(float(abs(rng.normal(4 if arm[i] == "TRA" else 8, 2))), 1)
        row[25] = int(max(1, rng.normal(4 if arm[i] == "TRA" else 5, 1.5)))
        row[26] = row[25] + int(rng.integers(2, 6))
        row[27] = int(rng.choice([85, 90, 95, 100]))
        rows.append(row)
    buf = io.BytesIO()
    pd.DataFrame(rows).to_excel(buf, index=False, header=False)
    return buf.getvalue()


@pytest.fixture()
async def owner(db_session: AsyncSession) -> User:
    u = User(
        email="cas@example.com",
        password_hash=hash_password("cas-pass"),
        role="researcher",
        display_name="CAS",
    )
    db_session.add(u)
    await db_session.commit()
    return u


async def _seed_version(db_session: AsyncSession, owner: User, xlsx: bytes) -> DatasetVersion:
    from app.services.storage import storage_from_settings

    storage = storage_from_settings()
    uri = storage.put("datasets/smoke/cas.xlsx", io.BytesIO(xlsx))
    project = Project(owner_id=owner.id, name="冒烟-真实布局", description="")
    db_session.add(project)
    await db_session.flush()
    parsed = parser.parse(xlsx, "excel")
    from app.engines import validation

    report = validation.validate(parsed.df)
    dataset = Dataset(
        project_id=project.id,
        name="临床数据采集表2.xlsx",
        source_type="excel",
        storage_uri=uri,
        file_hash="0" * 64,
        file_size=len(xlsx),
        status="VALIDATED",
        column_profile=parser.normalize_json_value(report.column_profiles),
        preview=parser.normalize_json_value(parser.preview_json(parsed.df)),
    )
    db_session.add(dataset)
    await db_session.flush()
    v = DatasetVersion(dataset_id=dataset.id, version_no=1, storage_uri=uri, transform_log=[])
    db_session.add(v)
    await db_session.commit()
    return v


@pytest.mark.usefixtures("worker_sync_db")
class TestRealLayoutWorkbook:
    async def test_parser_handles_two_level_header_and_units(
        self, db_session: AsyncSession, owner: User
    ) -> None:
        xlsx = _cas_like_workbook()
        res = parser.parse(xlsx, "excel")
        assert res.df.shape == (120, 28)  # 2 空尾列被丢弃
        assert list(res.df.columns)[:5] == [
            "序号",
            "入院日期",
            "手术日期",
            "出院日期",
            "入组分组(TRA/TFA)",
        ]
        assert "nan" not in [str(c) for c in res.df.columns]
        assert res.df["年龄"].astype(str).str.endswith("岁").all()  # 单位保留在值里

    async def test_validation_passes_without_blockers(
        self, db_session: AsyncSession, owner: User
    ) -> None:
        xlsx = _cas_like_workbook()
        res = parser.parse(xlsx, "excel")
        from app.engines import validation

        report = validation.validate(res.df)
        assert report.blockers == 0, [i.message for i in report.issues if i.severity == "blocker"]
        assert report.status in ("PASSED", "PASSED_WITH_WARNINGS")

    async def test_study_design_routes_to_group_comparison(
        self, db_session: AsyncSession, owner: User
    ) -> None:
        xlsx = _cas_like_workbook()
        res = parser.parse(xlsx, "excel")
        from app.engines.study_design import design_from_dataframe

        d = design_from_dataframe(res.df)
        assert d.design == "group_comparison"
        assert d.group_col == "入组分组(TRA/TFA)"
        assert d.outcomes[0]["column"] == "术后首次下床时间(h)"  # 主要结局排首位
        assert "术前Barthel指数" in d.baseline_cols and "术前Barthel指数" not in [
            o["column"] for o in d.outcomes
        ]

    async def test_full_worker_round_trip(
        self, client: AsyncClient, db_session: AsyncSession, owner: User
    ) -> None:
        """真实 worker（eager）→ Parquet → JSONB → Comparison → 报告上下文全部走通。"""
        version = await _seed_version(db_session, owner, _cas_like_workbook())
        resp = await client.post(
            f"{API}/analysis-runs/group-comparison",
            json={"dataset_version_id": str(version.id)},
            headers=_auth(owner),
        )
        assert resp.status_code == 202, resp.text
        run_id = resp.json()["id"]

        db_session.expunge_all()
        run = await db_session.get(AnalysisRun, __import__("uuid").UUID(run_id))
        assert run is not None and run.status == "COMPLETED", run.error if run else None
        assert run.task_type == "group_comparison"
        # 设计识别依据落库
        assert (run.task_detection or {}).get("design") == "group_comparison"

        comp = (
            await db_session.execute(sa.select(Comparison).where(Comparison.run_id == run.id))
        ).scalar_one()
        rec = comp.recommendation
        assert rec["group_col"] == "入组分组(TRA/TFA)"
        assert len(rec["outcomes"]) >= 3
        # 合成数据里 TRA 下床更快 → 主要结局调整效应应为正且显著
        primary = next(o for o in rec["outcomes"] if o["primary"])
        assert primary["p_value"] < 0.01
        assert primary["adjusted"] is not None, primary["adjusted_note"]
        assert len([c for c in comp.comparison_charts if c["kind"] == "love_plot"]) == 1

        # 报告上下文（会触发 PNG 嵌入 → 中文字体路径）必须可渲染。
        # assemble_report_payload 用同步 session（worker 侧），与既有 report 测试一致。
        from app.engines.reporting.context import build_report_context
        from app.workers import db as worker_db
        from app.workers.report_tasks import assemble_report_payload

        with worker_db.get_sync_session_factory()() as sdb:
            run_sync = sdb.get(AnalysisRun, run.id)
            payload = assemble_report_payload(sdb, run_sync)
        ctx = build_report_context(payload)
        keys = [s["key"] for s in ctx["sections"]]
        assert "gc_outcomes" in keys and "gc_table1" in keys
        assert all(s["applicable"] for s in ctx["sections"] if s["key"].startswith("gc_"))

    async def test_auto_analysis_routes_to_group_comparison(
        self, client: AsyncClient, db_session: AsyncSession, owner: User
    ) -> None:
        """一键分析在对照研究数据上必须创建 group_comparison run，而非预测 run。"""
        version = await _seed_version(db_session, owner, _cas_like_workbook(seed=1))
        resp = await client.post(
            f"{API}/datasets/{version.dataset_id}/auto-analysis", headers=_auth(owner)
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        # T-FIX 确认模式：先返回识别结果供确认，不创建 run
        assert body["status"] == "needs_confirmation"
        assert body["design"]["design"] == "group_comparison"
        assert body["group_col"] == "入组分组(TRA/TFA)"
        resp = await client.post(
            f"{API}/datasets/{version.dataset_id}/auto-analysis",
            json={"confirm": True},
            headers=_auth(owner),
        )
        body = resp.json()
        assert body["status"] == "created"
        assert body["task_type"] == "group_comparison"
        db_session.expunge_all()
        run = await db_session.get(AnalysisRun, __import__("uuid").UUID(body["run_id"]))
        assert run.task_type == "group_comparison" and run.status == "COMPLETED"


class TestPredictionPathStillWorks:
    """对照组：扁平预测数据集仍走预测任务，确保路由改动没有误伤。"""

    async def test_flat_binary_outcome_routes_to_classification(
        self, client: AsyncClient, db_session: AsyncSession, owner: User
    ) -> None:
        rng = np.random.default_rng(2)
        n = 100
        df = pd.DataFrame(
            {
                "age": rng.normal(60, 8, n).round(1),
                "crp": rng.lognormal(2, 1, n).round(2),
                "readmission_30d": rng.binomial(1, 0.25, n),
            }
        )
        buf = io.BytesIO()
        df.to_csv(buf, index=False)
        from app.engines import validation
        from app.services.storage import storage_from_settings

        storage = storage_from_settings()
        uri = storage.put("datasets/smoke/flat.csv", io.BytesIO(buf.getvalue()))
        project = Project(owner_id=owner.id, name="冒烟-预测", description="")
        db_session.add(project)
        await db_session.flush()
        parsed = parser.parse(buf.getvalue(), "csv")
        report = validation.validate(parsed.df)
        ds = Dataset(
            project_id=project.id,
            name="flat.csv",
            source_type="csv",
            storage_uri=uri,
            file_hash="0" * 64,
            file_size=len(buf.getvalue()),
            status="VALIDATED",
            column_profile=parser.normalize_json_value(report.column_profiles),
        )
        db_session.add(ds)
        await db_session.flush()
        v = DatasetVersion(dataset_id=ds.id, version_no=1, storage_uri=uri, transform_log=[])
        db_session.add(v)
        await db_session.commit()
        resp = await client.post(f"{API}/datasets/{ds.id}/auto-analysis", headers=_auth(owner))
        assert resp.status_code == 200, resp.text
        assert resp.json()["status"] == "needs_confirmation"
        resp = await client.post(
            f"{API}/datasets/{ds.id}/auto-analysis", json={"confirm": True}, headers=_auth(owner)
        )
        assert resp.json()["task_type"] == "classification"
