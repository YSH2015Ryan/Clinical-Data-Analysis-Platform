"""T-FEAT/T-FIX API 集成测试：一键自动分析、期刊图包、PDF 守门、report.error。

复用 test_analysis_api 的 fixture（researcher / version / worker_sync_db）。
"""

import io
import zipfile

import numpy as np
import pandas as pd
import pytest
import sqlalchemy as sa
from app.core.security import hash_password
from app.engines import parser, validation
from app.models.entities import Dataset, DatasetVersion, Report, User
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from tests.test_analysis_api import _auth, _make_version
from tests.test_analysis_api import researcher as _researcher_impl
from tests.test_analysis_api import version as _version_impl
from tests.test_analysis_api import worker_sync_db as _ws_impl

researcher = _researcher_impl
version = _version_impl
worker_sync_db = _ws_impl

API = "/api/v1"


def _readmission_csv() -> bytes:
    """含干预列 had_surgery 在结局列之前的合成数据（复现结局列误识别场景）。"""
    rng = np.random.default_rng(3)
    n = 120
    had_surgery = rng.binomial(1, 0.3, n)
    logit = -2.5 + 0.03 * (rng.normal(60, 10, n) - 60) + 0.8 * had_surgery
    label = rng.binomial(1, 1 / (1 + np.exp(-logit)))
    return (
        pd.DataFrame(
            {"age": rng.normal(60, 10, n), "had_surgery": had_surgery, "readmission_30d": label}
        )
        .to_csv(index=False)
        .encode()
    )


async def _attach_profile(db_session: AsyncSession, version: DatasetVersion) -> None:
    """用真实校验管线为 dataset 生成 column_profile（auto-analysis 依赖）。"""
    from app.services.storage import key_from_uri, storage_from_settings

    dataset = await db_session.get(Dataset, version.dataset_id)
    raw = storage_from_settings().get(key_from_uri(version.storage_uri))
    parsed = parser.parse(raw, "csv")
    report = validation.validate(parsed.df)
    dataset.column_profile = parser.normalize_json_value(report.column_profiles)
    dataset.preview = parser.normalize_json_value(parser.preview_json(parsed.df))
    dataset.status = "VALIDATED"
    await db_session.commit()


@pytest.fixture()
async def profiled_version(db_session: AsyncSession, researcher: User) -> DatasetVersion:
    v = await _make_version(db_session, researcher, _readmission_csv(), "auto_clf")
    await _attach_profile(db_session, v)
    return v


@pytest.fixture()
async def viewer(db_session: AsyncSession) -> User:
    u = User(
        email="viewer@example.com",
        password_hash=hash_password("v-pass"),
        role="viewer",
        display_name="Viewer",
    )
    db_session.add(u)
    await db_session.commit()
    return u


@pytest.mark.usefixtures("worker_sync_db")
class TestAutoAnalysis:
    async def test_creates_run_with_detected_outcome(
        self,
        client: AsyncClient,
        db_session: AsyncSession,
        researcher: User,
        profiled_version: DatasetVersion,
    ) -> None:
        # T-FIX 确认模式：默认不创建 run，先返回识别结果供研究者确认
        resp = await client.post(
            f"{API}/datasets/{profiled_version.dataset_id}/auto-analysis",
            headers=_auth(researcher),
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "needs_confirmation"
        assert body["task_type"] == "classification"
        assert body["run_id"] is None
        assert body["outcomes"] and body["outcomes"][0]["column"] == "readmission_30d"
        assert "logreg" in body["proposed_models"]
        assert body["design"]["design"] == "prediction"

        # 确认后才创建
        resp = await client.post(
            f"{API}/datasets/{profiled_version.dataset_id}/auto-analysis",
            json={"confirm": True},
            headers=_auth(researcher),
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "created"
        assert body["task_type"] == "classification"
        assert body["run_id"]

        db_session.expunge_all()
        run = (
            await db_session.execute(
                sa.text(
                    "SELECT task_type, status, preprocess_config FROM analysis_runs WHERE id = :id"
                ),
                {"id": body["run_id"]},
            )
        ).one()
        assert run.status == "COMPLETED"  # eager worker 已完成
        assert run.preprocess_config["target"]["label_col"] == "readmission_30d"

    async def test_explicit_label_overrides_detection(
        self,
        client: AsyncClient,
        researcher: User,
        profiled_version: DatasetVersion,
    ) -> None:
        resp = await client.post(
            f"{API}/datasets/{profiled_version.dataset_id}/auto-analysis",
            json={"label_col": "readmission_30d", "models": ["logreg"], "confirm": True},
            headers=_auth(researcher),
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "created"

    async def test_unknown_model_400(
        self,
        client: AsyncClient,
        researcher: User,
        profiled_version: DatasetVersion,
    ) -> None:
        resp = await client.post(
            f"{API}/datasets/{profiled_version.dataset_id}/auto-analysis",
            json={"label_col": "readmission_30d", "models": ["not_a_model"], "confirm": True},
            headers=_auth(researcher),
        )
        assert resp.status_code == 400
        assert resp.json()["code"] == "PLUGIN_UNAVAILABLE"

    async def test_unprofiled_dataset_400(
        self, client: AsyncClient, researcher: User, version: DatasetVersion
    ) -> None:
        resp = await client.post(
            f"{API}/datasets/{version.dataset_id}/auto-analysis", headers=_auth(researcher)
        )
        assert resp.status_code == 400
        assert resp.json()["code"] == "DRAFT_UNAVAILABLE"

    async def test_viewer_403(
        self, client: AsyncClient, viewer: User, profiled_version: DatasetVersion
    ) -> None:
        resp = await client.post(
            f"{API}/datasets/{profiled_version.dataset_id}/auto-analysis", headers=_auth(viewer)
        )
        assert resp.status_code == 403

    async def test_not_found_404(self, client: AsyncClient, researcher: User) -> None:
        import uuid

        resp = await client.post(
            f"{API}/datasets/{uuid.uuid4()}/auto-analysis", headers=_auth(researcher)
        )
        assert resp.status_code == 404


@pytest.mark.usefixtures("worker_sync_db")
class TestFiguresZip:
    async def _completed_run(
        self,
        client: AsyncClient,
        researcher: User,
        version: DatasetVersion,
        models: list[str] | None = None,
    ) -> str:
        from tests.test_analysis_api import _body

        resp = await client.post(
            f"{API}/analysis-runs",
            json=_body(version.id, models or ["dummy"]),
            headers=_auth(researcher),
        )
        assert resp.status_code == 202
        return resp.json()["id"]

    async def test_zip_200_with_legends(
        self, client: AsyncClient, researcher: User, version: DatasetVersion
    ) -> None:
        run_id = await self._completed_run(client, researcher, version, models=["logreg"])
        resp = await client.get(
            f"{API}/analysis-runs/{run_id}/figures.zip", headers=_auth(researcher)
        )
        assert resp.status_code == 200, resp.text
        assert resp.headers["content-type"] == "application/zip"
        assert "attachment" in resp.headers["content-disposition"]
        names = zipfile.ZipFile(io.BytesIO(resp.content)).namelist()
        assert "legends.md" in names
        assert "chart_assets.json" in names
        assert any(n.endswith(".png") for n in names)
        assert any(n.endswith(".svg") for n in names)

    async def test_no_figures_400_for_model_without_artifacts(
        self, client: AsyncClient, researcher: User, version: DatasetVersion
    ) -> None:
        run_id = await self._completed_run(client, researcher, version, models=["dummy"])
        resp = await client.get(
            f"{API}/analysis-runs/{run_id}/figures.zip", headers=_auth(researcher)
        )
        assert resp.status_code == 400
        assert resp.json()["code"] == "NO_FIGURES"

    async def test_not_found_404(self, client: AsyncClient, researcher: User) -> None:
        import uuid

        resp = await client.get(
            f"{API}/analysis-runs/{uuid.uuid4()}/figures.zip", headers=_auth(researcher)
        )
        assert resp.status_code == 404

    async def test_cross_owner_403(
        self,
        client: AsyncClient,
        db_session: AsyncSession,
        researcher: User,
        version: DatasetVersion,
    ) -> None:
        """M4 安全审查补项：另一个 researcher 下载不属于自己的 run 的图包 → 403。

        端点依赖 get_current_user（非 require_role），属主校验在 service 层经
        get_comparison(db, user, run_id) 完成；此前只有"随机 UUID → 404"的用例，
        没有覆盖"存在但不属于你"。
        """
        run_id = await self._completed_run(client, researcher, version, models=["logreg"])
        other = User(
            email="fig-other@example.com",
            password_hash=hash_password("o-pass"),
            role="researcher",
            display_name="O",
        )
        db_session.add(other)
        await db_session.commit()
        resp = await client.get(f"{API}/analysis-runs/{run_id}/figures.zip", headers=_auth(other))
        assert resp.status_code == 403

    async def test_viewer_cannot_bypass_owner_check(
        self,
        client: AsyncClient,
        db_session: AsyncSession,
        researcher: User,
        version: DatasetVersion,
    ) -> None:
        """viewer 角色对他人 run 的图包同样 403（端点只要求登录，属主校验是唯一防线）。"""
        run_id = await self._completed_run(client, researcher, version, models=["logreg"])
        v = User(
            email="fig-viewer@example.com",
            password_hash=hash_password("v-pass"),
            role="viewer",
            display_name="V",
        )
        db_session.add(v)
        await db_session.commit()
        resp = await client.get(f"{API}/analysis-runs/{run_id}/figures.zip", headers=_auth(v))
        assert resp.status_code == 403


@pytest.mark.usefixtures("worker_sync_db")
class TestReportGuards:
    async def test_pdf_unavailable_400_when_weasyprint_missing(
        self,
        client: AsyncClient,
        db_session: AsyncSession,
        researcher: User,
        version: DatasetVersion,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import app.engines.reporting.pdf as pdf_mod

        monkeypatch.setattr(pdf_mod, "pdf_available", lambda: False)
        from tests.test_analysis_api import _body

        run_id = (
            await client.post(
                f"{API}/analysis-runs", json=_body(version.id, ["dummy"]), headers=_auth(researcher)
            )
        ).json()["id"]
        resp = await client.post(
            f"{API}/reports", json={"run_id": run_id, "format": "pdf"}, headers=_auth(researcher)
        )
        assert resp.status_code == 400
        assert resp.json()["code"] == "PDF_UNAVAILABLE"

    async def test_invalid_run_state_takes_precedence_over_pdf_guard(
        self,
        client: AsyncClient,
        researcher: User,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """回归：业务状态错误应优先于环境能力错误（此前 PDF 守门抢先返回）。"""
        import uuid

        import app.engines.reporting.pdf as pdf_mod

        monkeypatch.setattr(pdf_mod, "pdf_available", lambda: False)
        resp = await client.post(
            f"{API}/reports",
            json={"run_id": str(uuid.uuid4()), "format": "pdf"},
            headers=_auth(researcher),
        )
        assert resp.status_code == 404  # 归属/存在性校验先于 PDF 守门
        assert resp.json()["code"] != "PDF_UNAVAILABLE"

    async def test_report_out_contains_error_field(
        self, client: AsyncClient, researcher: User, version: DatasetVersion
    ) -> None:
        from tests.test_analysis_api import _body

        run_id = (
            await client.post(
                f"{API}/analysis-runs", json=_body(version.id, ["dummy"]), headers=_auth(researcher)
            )
        ).json()["id"]
        resp = await client.post(
            f"{API}/reports", json={"run_id": run_id, "format": "html"}, headers=_auth(researcher)
        )
        assert resp.status_code == 202
        assert "error" in resp.json()
        assert resp.json()["error"] is None

    async def test_failed_report_persists_reason(
        self,
        client: AsyncClient,
        db_session: AsyncSession,
        researcher: User,
        version: DatasetVersion,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """worker 渲染异常时 report.error 必须写入（此前永远为空）。"""
        import uuid

        import app.workers.report_tasks as rt

        from tests.test_analysis_api import _body

        run_id = (
            await client.post(
                f"{API}/analysis-runs", json=_body(version.id, ["dummy"]), headers=_auth(researcher)
            )
        ).json()["id"]

        def boom(*_a, **_k):
            raise RuntimeError("synthetic render failure")

        monkeypatch.setattr(rt, "render_html", boom)
        resp = await client.post(
            f"{API}/reports", json={"run_id": run_id, "format": "html"}, headers=_auth(researcher)
        )
        assert resp.status_code == 202
        report_id = uuid.UUID(resp.json()["id"])

        db_session.expunge_all()
        again = await db_session.get(Report, report_id)
        assert again is not None
        assert again.status == "FAILED"
        assert again.error is not None
        assert "synthetic render failure" in again.error
