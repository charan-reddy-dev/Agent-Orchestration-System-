"""Deterministic fault injection for chaos tests and offline demos (ADR 0035).

    AOS_FAULTS="provider_timeout@writer:1,provider_unreachable@planner:9"

Each rule is `kind@step[:count]`: the next `count` calls (default 1) of that agent step fail
the way a provider outage does, in this worker process. Kinds:

- `provider_timeout`: a TransientError like a model call that timed out; the worker retries
  with backoff and the run continues once the fault has been used up.
- `provider_unreachable`: a TransientError like a refused connection; with a count at least
  the worker's attempts (AOS_JOB_MAX_ATTEMPTS) the run fails visibly with a retryable reason.
- `step_error`: a StepFailed, the deterministic failure a malformed model answer causes.

Steps: planner, research, writer, reviewer, or `any`. Injected faults are applied outside the
model fallback (ADR 0030), so they exercise the worker's retry and failure paths. Like
AOS_CRASH_AT (worker crashes), this is refused in production by configuration validation.
"""

import threading
from dataclasses import dataclass, replace
from functools import lru_cache
from typing import Any, Literal, get_args

from app.agents.base import AgentSuite
from app.workflow.errors import StepFailed, TransientError

FaultKind = Literal["provider_timeout", "provider_unreachable", "step_error"]
FaultStep = Literal["planner", "research", "writer", "reviewer", "any"]
MAX_COUNT = 1000


@dataclass(frozen=True)
class FaultRule:
    kind: FaultKind
    step: FaultStep
    count: int


def parse_faults(spec: str) -> tuple[FaultRule, ...]:
    """Parse and validate an AOS_FAULTS value; raises ValueError naming the bad rule."""
    rules = []
    for raw in (part.strip() for part in spec.split(",")):
        if not raw:
            continue
        kind, sep, rest = raw.partition("@")
        step, _, count_text = rest.partition(":")
        if not sep or kind not in get_args(FaultKind) or step not in get_args(FaultStep):
            raise ValueError(
                f"invalid AOS_FAULTS rule {raw!r}: expected kind@step[:count] with kind in "
                f"{', '.join(get_args(FaultKind))} and step in {', '.join(get_args(FaultStep))}"
            )
        if count_text and not (count_text.isdigit() and 1 <= int(count_text) <= MAX_COUNT):
            raise ValueError(f"invalid AOS_FAULTS count in {raw!r}: 1..{MAX_COUNT}")
        rules.append(FaultRule(kind, step, int(count_text or 1)))  # type: ignore[arg-type]
    return tuple(rules)


class FaultInjector:
    """Fires each rule `count` times across this process's worker passes."""

    def __init__(self, rules: tuple[FaultRule, ...]) -> None:
        self._lock = threading.Lock()
        self._remaining = {i: rule.count for i, rule in enumerate(rules)}
        self.rules = rules
        self.fired: list[tuple[FaultKind, str]] = []

    def check(self, step: str) -> None:
        with self._lock:
            for i, rule in enumerate(self.rules):
                if rule.step not in (step, "any") or self._remaining[i] <= 0:
                    continue
                self._remaining[i] -= 1
                self.fired.append((rule.kind, step))
                if rule.kind == "provider_timeout":
                    raise TransientError(f"{step}: model call timed out (injected fault)", retry_after=0.0)
                if rule.kind == "provider_unreachable":
                    raise TransientError(
                        f"{step}: model provider unreachable: connection refused (injected fault)"
                    )
                raise StepFailed(step, "model returned malformed output (injected fault)")


@lru_cache
def injector_for(spec: str) -> FaultInjector:
    """One injector per spec and process, so counts carry over between a run's passes."""
    return FaultInjector(parse_faults(spec))


class _Faulty:
    def __init__(self, inner: Any, step: str, injector: FaultInjector) -> None:
        self.inner, self.step, self.injector = inner, step, injector

    def __getattr__(self, name: str) -> Any:
        target = getattr(self.inner, name)
        if not callable(target):
            return target

        def call(*args: Any, **kwargs: Any) -> Any:
            self.injector.check(self.step)
            return target(*args, **kwargs)

        return call


def with_faults(suite: AgentSuite, injector: FaultInjector) -> AgentSuite:
    return replace(
        suite,
        planner=_Faulty(suite.planner, "planner", injector),
        researcher=_Faulty(suite.researcher, "research", injector),
        writer=_Faulty(suite.writer, "writer", injector),
        reviewer=_Faulty(suite.reviewer, "reviewer", injector),
    )
