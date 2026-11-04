"""Plan (P): choose a remediation for the confirmed symptoms."""
from .knowledge import Knowledge
from .model import Action, Plan


def make_plan(symptoms: list, kb: Knowledge) -> Plan:
    if not symptoms:
        return Plan(Action.NONE)
    current = kb.current()
    rules = ", ".join(s.rule for s in symptoms)
    if current is None or current.status != "candidate":
        # The fault is not attributable to a fresh release: rolling back would
        # not help, so a human is paged instead.
        return Plan(Action.ESCALATE, reason=f"{rules} on non-candidate release", symptoms=symptoms)
    target = kb.last_healthy(before=current)
    if target is None:
        return Plan(Action.ESCALATE, reason=f"{rules}; no healthy release to roll back to",
                    symptoms=symptoms)
    return Plan(Action.ROLLBACK, reason=rules, target_version=target.version, symptoms=symptoms)
