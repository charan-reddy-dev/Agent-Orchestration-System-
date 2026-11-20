"""personal workspaces and report revision requests (ADR 0034)

Revision ID: 0013
Revises: 0012
Create Date: 2026-11-20

Additive: a nullable column, and a wider check on approval decisions. The build at 0012 keeps
working on this schema (ADR 0020): it never writes 'revise', and reads it as "not approved".
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("users", sa.Column("personal_workspace_at", sa.DateTime(timezone=True), nullable=True))
    # Everyone who already has a workspace has been provisioned: only people without one get
    # a personal workspace, and only once.
    op.execute(
        "UPDATE users SET personal_workspace_at = now() "
        "WHERE EXISTS (SELECT 1 FROM memberships m WHERE m.user_id = users.id)"
    )
    op.drop_constraint(op.f("ck_approvals_decision"), "approvals", type_="check")
    op.create_check_constraint(
        op.f("ck_approvals_decision"), "approvals", "decision IN ('approve', 'reject', 'revise')"
    )
    op.execute("INSERT INTO schema_compatibility (code_revision) VALUES ('0013')")


def downgrade() -> None:
    op.execute("DELETE FROM schema_compatibility WHERE code_revision = '0013'")
    op.execute("UPDATE approvals SET decision = 'reject' WHERE decision = 'revise'")
    op.drop_constraint(op.f("ck_approvals_decision"), "approvals", type_="check")
    op.create_check_constraint(op.f("ck_approvals_decision"), "approvals", "decision IN ('approve', 'reject')")
    op.drop_column("users", "personal_workspace_at")
