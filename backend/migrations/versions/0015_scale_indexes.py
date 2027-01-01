"""add scale indexes for foreign-key cascades, pagination, and maintenance cleanup

Revision ID: 0015
Revises: 0014
Create Date: 2027-01-01

Purely additive indexes; builds at 0014 continue to run cleanly (ADR 0020).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index("ix_runs_brief_id", "runs", ["brief_id"])
    op.create_index("ix_runs_parent_run_id", "runs", ["parent_run_id"])
    op.create_index("ix_report_exports_approval_id", "report_exports", ["approval_id"])
    op.create_index("ix_report_exports_run_created", "report_exports", ["run_id", sa.desc("created_at")])
    op.create_index("ix_uploads_workspace_created", "uploads", ["workspace_id", sa.desc("created_at")])
    op.create_index("ix_audit_events_workspace_id_desc", "audit_events", ["workspace_id", sa.desc("id")])
    op.create_index("ix_oidc_login_states_expires_at", "oidc_login_states", ["expires_at"])
    op.execute("INSERT INTO schema_compatibility (code_revision) VALUES ('0015')")


def downgrade() -> None:
    op.execute("DELETE FROM schema_compatibility WHERE code_revision = '0015'")
    op.drop_index("ix_oidc_login_states_expires_at", table_name="oidc_login_states")
    op.drop_index("ix_audit_events_workspace_id_desc", table_name="audit_events")
    op.drop_index("ix_uploads_workspace_created", table_name="uploads")
    op.drop_index("ix_report_exports_run_created", table_name="report_exports")
    op.drop_index("ix_report_exports_approval_id", table_name="report_exports")
    op.drop_index("ix_runs_parent_run_id", table_name="runs")
    op.drop_index("ix_runs_brief_id", table_name="runs")
