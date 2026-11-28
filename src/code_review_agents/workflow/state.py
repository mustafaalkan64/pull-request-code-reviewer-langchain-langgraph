"""LangGraph state schema and reducers for concurrent multi-agent code review."""

from __future__ import annotations

import operator
from typing import Annotated, TypedDict

from code_review_agents.models import (
    AgentCategory,
    CodeReviewRequest,
    EmailNotificationResult,
    HumanApprovalDecision,
    LeadReviewDecision,
    PrCommentResult,
    SpecialistReviewResult,
)


def merge_reviews(
    existing: dict[str, SpecialistReviewResult] | None,
    incoming: dict[str, SpecialistReviewResult] | None,
) -> dict[str, SpecialistReviewResult]:
    """Reducer that safely merges concurrent specialist agent results by category."""
    merged = dict(existing or {})
    if incoming:
        merged.update(incoming)
    return merged


class CodeReviewState(TypedDict, total=False):
    """Shared LangGraph workflow state across parallel agents, Lead Reviewer, and HITL."""

    request: CodeReviewRequest
    iteration: int
    max_iterations: int
    target_agents: list[AgentCategory]
    reanalysis_feedback: dict[str, str]
    reviews: Annotated[dict[str, SpecialistReviewResult], merge_reviews]
    aggregated_summary: str
    lead_decision: LeadReviewDecision | None
    human_approval_required: bool
    human_decision: HumanApprovalDecision | None
    pr_comment_result: PrCommentResult | None
    email_result: EmailNotificationResult | None
    final_status: str
    execution_log: Annotated[list[str], operator.add]
