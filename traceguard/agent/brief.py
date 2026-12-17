"""The IncidentBrief the agent produces, and the verifier that enforces "no evidence, no claim".

Every statement in a brief is a Claim that lists evidence ids. An evidence id is only valid if a
tool call made during *this* incident returned it (the Toolbox records them). The verifier
drops every claim without valid evidence and records what it dropped, so a reader can see that
something was removed and why.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Claim(Strict):
    text: str = Field(min_length=1)
    evidence: list[str] = Field(description="evidence ids returned by tool calls")


class RootCause(Strict):
    service: str
    claims: list[Claim]


class Action(Strict):
    action: Literal["scale_service", "rollback_deploy", "investigate"]
    service: str
    replicas: int | None = None
    to_revision: int | None = None
    reason: str
    evidence: list[str]


class CustomerEstimate(Strict):
    value: int | None
    method: str
    evidence: list[str]


class BriefDraft(Strict):
    """What a planner must return (the LLM fills this through the submit_brief tool)."""
    summary: Claim
    severity: Literal["SEV1", "SEV2", "SEV3"]
    likely_root_cause: RootCause
    blast_radius: list[str]
    affected_customers_estimate: CustomerEstimate
    recommended_actions: list[Action]
    confidence: float = Field(ge=0.0, le=1.0)


class IncidentBrief(BriefDraft):
    incident_id: str
    planner: Literal["llm", "deterministic"]
    evidence: list[dict]
    removed_claims: list[dict]
    notes: list[str] = []


def verify(draft: BriefDraft, known: dict[str, dict]) -> tuple[BriefDraft, list[dict]]:
    """Keep only claims whose evidence ids are all known; return (clean draft, removed)."""
    removed: list[dict] = []

    def ok(where: str, text: str, ids: list[str]) -> bool:
        bad = [i for i in ids if i not in known]
        if not ids or bad:
            removed.append({"where": where, "text": text,
                            "reason": "no evidence" if not ids else f"unknown evidence {bad}"})
            return False
        return True

    d = draft.model_copy(deep=True)
    if not ok("summary", d.summary.text, d.summary.evidence):
        d.summary = Claim(text="Alert raised; no evidence-backed summary.", evidence=[])
    d.likely_root_cause.claims = [c for c in d.likely_root_cause.claims
                                  if ok("root_cause", c.text, c.evidence)]
    if not d.likely_root_cause.claims:
        d.likely_root_cause.service = "unknown"
        d.confidence = min(d.confidence, 0.2)
    d.recommended_actions = [a for a in d.recommended_actions
                             if ok("action", f"{a.action} {a.service}: {a.reason}", a.evidence)]
    est = d.affected_customers_estimate
    if est.value is not None and not ok("customers", est.method, est.evidence):
        d.affected_customers_estimate = CustomerEstimate(value=None, method="no evidence",
                                                         evidence=[])
    return d, removed


def submit_brief_tool() -> dict:
    """JSON schema for the LLM's submit_brief tool (strict: arguments must match exactly)."""
    return {"name": "submit_brief",
            "description": "Submit the final incident brief. Every claim, action and estimate "
                           "must cite evidence ids that earlier tool results returned. Claims "
                           "without valid evidence are deleted.",
            "strict": True, "input_schema": _strict_schema(BriefDraft.model_json_schema())}


def _strict_schema(schema: dict) -> dict:
    """Inline $defs and make every object closed + fully required (what strict mode needs)."""
    defs = schema.pop("$defs", {})

    def walk(node):
        if isinstance(node, dict):
            if "$ref" in node:
                return walk(dict(defs[node["$ref"].split("/")[-1]]))
            # strict mode rejects numeric/string constraints; Pydantic re-checks them locally
            drop = ("title", "default", "minimum", "maximum", "exclusiveMinimum",
                    "exclusiveMaximum", "multipleOf", "minLength", "maxLength")
            node = {k: ({p: walk(s) for p, s in v.items()} if k == "properties" else walk(v))
                    for k, v in node.items() if k not in drop}
            if node.get("type") == "object" and "properties" in node:
                node["additionalProperties"] = False
                node["required"] = list(node["properties"])
            return node
        if isinstance(node, list):
            return [walk(x) for x in node]
        return node

    return walk(schema)
