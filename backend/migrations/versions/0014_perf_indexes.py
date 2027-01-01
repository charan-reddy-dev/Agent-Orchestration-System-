"""add high-impact performance indexes for huge accounts and maintenance loops

Revision ID: 0014
Revises: 0013
Create Date: 2027-01-01

Purely additive indexes; builds at 0013 continue to run cleanly (ADR 0020).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index("ix_rate_limit_counters_window_start", "rate_limit_counters", ["window_start"])
    op.create_index(
        "ix_access_requests_decided_partial",
        "access_requests",
        ["decided_at"],
        postgresql_where=sa.text("status != 'pending'"),
        sqlite_where=sa.text("status != 'pending'"),
    )
    op.create_index(
        "ix_budget_reservations_ws_created", "budget_reservations", ["workspace_id", "created_at"]
    )
    op.create_index(
        "ix_budget_reservations_kind_status_created",
        "budget_reservations",
        ["kind", "status", "created_at"],
    )
    op.create_index("ix_runs_state_updated", "runs", ["state", "updated_at"])
    op.create_index("ix_run_jobs_waiting_deadline", "run_jobs", ["state", "wait_deadline_at"])
    op.create_index("ix_run_jobs_leased_expiry", "run_jobs", ["state", "lease_expires_at"])
    op.create_index("ix_run_events_run_type_id", "run_events", ["run_id", "event_type", "id"])
    op.create_index("ix_evidence_passages_run_source", "evidence_passages", ["run_id", "source_id"])
    op.create_index("ix_users_lower_email", "users", [sa.text("lower(email)")])
    op.execute("INSERT INTO schema_compatibility (code_revision) VALUES ('0014')")


def downgrade() -> None:
    op.execute("DELETE FROM schema_compatibility WHERE code_revision = '0014'")
    op.drop_index("ix_users_lower_email", table_name="users")
    op.drop_index("ix_evidence_passages_run_source", table_name="evidence_passages")
    op.drop_index("ix_run_events_run_type_id", table_name="run_events")
    op.drop_index("ix_run_jobs_leased_expiry", table_name="run_jobs")
    op.drop_index("ix_run_jobs_waiting_deadline", table_name="run_jobs")
    op.drop_index("ix_runs_state_updated", table_name="runs")
    op.drop_index("ix_budget_reservations_kind_status_created", table_name="budget_reservations")
    op.drop_index("ix_budget_reservations_ws_created", table_name="budget_reservations")
    op.drop_index("ix_access_requests_decided_partial", table_name="access_requests")
    op.drop_index("ix_rate_limit_counters_window_start", table_name="rate_limit_counters")
