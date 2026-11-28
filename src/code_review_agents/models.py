"""Domain models for the multi-agent LangGraph code review workflow."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

AgentCategory = Literal["security", "code_quality", "architecture", "test"]


class CodeReviewRequest(BaseModel):
    diff: str
    source_description: str
    repository_owner: str = ""
    repository_name: str = ""
    pull_request_number: int = 0


class SpecialistReviewResult(BaseModel):
    agent_name: str
    category: AgentCategory
    findings_markdown: str
    cited_standards: list[str] = Field(default_factory=list)
    has_critical_issues: bool = False
    iteration: int = 1
    duration_seconds: float = 0.0


class LeadReviewDecision(BaseModel):
    approved: bool = True
    needs_reanalysis: bool = False
    reanalysis_agents: list[AgentCategory] = Field(default_factory=list)
    reanalysis_feedback: dict[str, str] = Field(default_factory=dict)
    has_critical_findings: bool = False
    critical_summary: str = ""
    decision_reason: str = ""
    audit_summary: str = ""
    final_pr_comment_markdown: str = ""


class HumanApprovalDecision(BaseModel):
    approved: bool
    reviewer: str = "Human Reviewer"
    notes: str = ""


class PrCommentResult(BaseModel):
    posted_to_github: bool
    comment_url: str | None = None
    status_message: str


class EmailNotificationResult(BaseModel):
    sent: bool
    status_message: str


class WorkflowFinalReport(BaseModel):
    thread_id: str
    approved_by_lead: bool
    human_approval_required: bool
    human_approved: bool | None = None
    reanalysis_iterations: int
    pr_comment_posted: bool
    pr_comment_url: str | None = None
    email_sent: bool
    summary: str
    final_comment_markdown: str
