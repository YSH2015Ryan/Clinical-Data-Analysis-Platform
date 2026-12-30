"""Add reports.error column (T-FIX: persist report failure reason).

Previously Report had no error column, so a FAILED report (e.g. PDF rendering
failure) exposed no reason to the user. The worker now writes the exception.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012_report_error"
down_revision: str | None = "0011_exploratory_mode"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("reports", sa.Column("error", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("reports", "error")
