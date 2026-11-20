"""Human approval decisions bound to an exact artifact version and digest (FR-04)."""

from typing import Literal

from pydantic import Field, model_validator

from app.contracts.common import Sha256Hex, ShortText, StrictModel, artifact_digest


class ApprovalDecision(StrictModel):
    artifact_kind: Literal["plan", "report"]
    artifact_version: int = Field(ge=1)
    artifact_digest: Sha256Hex
    # "revise" sends a report back to the writer with the comment as instructions (ADR 0034).
    decision: Literal["approve", "reject", "revise"]
    comment: ShortText | None = None

    @model_validator(mode="after")
    def _revision_needs_instructions(self) -> ApprovalDecision:
        if self.decision == "revise":
            if self.artifact_kind != "report":
                raise ValueError("only a report can be sent back for revision")
            if not (self.comment or "").strip():
                raise ValueError("a revision request needs a comment saying what to change")
        return self


class StaleApproval(ValueError):
    pass


def check_decision_matches(decision: ApprovalDecision, current_version: int, current: object) -> None:
    """Reject decisions made against anything other than the exact current artifact.
    Permission checks happen separately, at decision time, in the API layer."""
    if decision.artifact_version != current_version:
        raise StaleApproval(
            f"decision targets version {decision.artifact_version}; current is {current_version}"
        )
    if decision.artifact_digest != artifact_digest(current):
        raise StaleApproval("decision digest does not match the current artifact")
