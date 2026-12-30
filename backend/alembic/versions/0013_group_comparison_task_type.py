"""Allow task_type='group_comparison' on analysis_runs (T-FEAT).

Group comparison (exposure vs outcomes, Table 1 + tests + adjusted models) is a
new study design routed automatically from column profiles. It reuses the
AnalysisRun/Comparison tables; only the CHECK constraint needs widening.

Uses raw DDL so the constraint name is exactly what both alembic-created and
Base.metadata.create_all-created databases use (naming-convention independent).
"""

from collections.abc import Sequence

from alembic import op
from sqlalchemy import text

revision: str = "0013_group_comparison_task_type"
down_revision: str | None = "0012_report_error"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_NEW = (
    "task_type IN ('survival','classification','regression','time_series','group_comparison')"
)
_OLD = "task_type IN ('survival','classification','regression','time_series')"


def _constraint_names(conn) -> list[str]:  # noqa: ANN001
    rows = conn.execute(
        text(
            "SELECT conname FROM pg_constraint WHERE conrelid = 'analysis_runs'::regclass "
            "AND contype = 'c' AND pg_get_constraintdef(oid) ILIKE '%task_type%'"
        )
    )
    return [r[0] for r in rows]


def upgrade() -> None:
    conn = op.get_bind()
    for name in _constraint_names(conn):
        op.execute(f"ALTER TABLE analysis_runs DROP CONSTRAINT {name}")
    op.execute(
        f"ALTER TABLE analysis_runs ADD CONSTRAINT ck_analysis_runs_task_type CHECK ({_NEW})"
    )


def downgrade() -> None:
    conn = op.get_bind()
    for name in _constraint_names(conn):
        op.execute(f"ALTER TABLE analysis_runs DROP CONSTRAINT {name}")
    op.execute(
        f"ALTER TABLE analysis_runs ADD CONSTRAINT ck_analysis_runs_task_type CHECK ({_OLD})"
    )
