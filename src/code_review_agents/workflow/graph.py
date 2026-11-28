"""LangGraph multi-agent code review workflow with parallel fan-out, RAG, re-analysis loop, HITL, and checkpointing."""

from __future__ import annotations

import json
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Literal

from langchain_core.messages import SystemMessage
from langchain_core.prompts import ChatPromptTemplate
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Send, interrupt

from code_review_agents.agents.prompts import (
    ARCHITECTURE_SYSTEM_PROMPT,
    CODE_QUALITY_SYSTEM_PROMPT,
    LEAD_REVIEWER_SYSTEM_PROMPT,
    SECURITY_SYSTEM_PROMPT,
    TEST_SYSTEM_PROMPT,
)
from code_review_agents.config import AppSettings
from code_review_agents.models import (
    AgentCategory,
    HumanApprovalDecision,
    LeadReviewDecision,
    SpecialistReviewResult,
)
from code_review_agents.rag import RepositoryStandardsRAG
from code_review_agents.services import (
    GitHubPrCommentService,
    LLMClientFactory,
    SmtpEmailService,
)
from code_review_agents.workflow.state import CodeReviewState

ALL_SPECIALIST_AGENTS: list[AgentCategory] = [
    "security",
    "code_quality",
    "architecture",
    "test",
]

AGENT_NODE_MAP: dict[AgentCategory, str] = {
    "security": "security_agent",
    "code_quality": "code_quality_agent",
    "architecture": "architecture_agent",
    "test": "test_agent",
}

_AGENT_META: dict[AgentCategory, tuple[str, str]] = {
    "security": ("SecurityReviewerAgent", SECURITY_SYSTEM_PROMPT),
    "code_quality": ("CodeQualityReviewerAgent", CODE_QUALITY_SYSTEM_PROMPT),
    "architecture": ("ArchitectureReviewerAgent", ARCHITECTURE_SYSTEM_PROMPT),
    "test": ("TestVerificationAgent", TEST_SYSTEM_PROMPT),
}


def create_sqlite_checkpointer(db_path: str | Path) -> tuple[SqliteSaver, sqlite3.Connection]:
    """Create a persistent SQLite checkpointer for LangGraph workflow resumption."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    saver = SqliteSaver(conn)
    saver.setup()
    return saver, conn


def _extract_json_block(text: str) -> str | None:
    if not text or not text.strip():
        return None
    fenced = re.search(r"```(?:json)?\s*(\{[\s\S]*?\})\s*```", text, re.IGNORECASE)
    if fenced:
        return fenced.group(1).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        return text[start : end + 1].strip()
    return None


def _sanitize_utf8(text: str) -> str:
    """Repair valid UTF-16 surrogate pairs and strip lone surrogates so UTF-8 encoding never fails."""
    if not text:
        return ""
    repaired = text.encode("utf-16", "surrogatepass").decode("utf-16", errors="ignore")
    return repaired.encode("utf-8", errors="ignore").decode("utf-8")


def _normalize_pr_markdown(text: str) -> str:
    """Clean up double-escaped newlines, quotes, and \\uXXXX surrogate pairs from LLM JSON output."""
    if not text:
        return ""

    cleaned = _sanitize_utf8(text).strip()

    # Decode literal \uXXXX escapes (including UTF-16 surrogate pairs like \uD83C\uDFE9)
    if "\\u" in cleaned:
        def _decode_unicode_seq(match: re.Match[str]) -> str:
            raw = match.group(0)
            try:
                decoded = raw.encode("ascii").decode("unicode_escape")
                return _sanitize_utf8(decoded)
            except Exception:
                return raw

        cleaned = re.sub(r"(?:\\u[0-9a-fA-F]{4})+", _decode_unicode_seq, cleaned)

    # Convert literal double-escaped newlines/tabs/quotes into real formatting
    if "\\n" in cleaned:
        cleaned = cleaned.replace("\\r\\n", "\n").replace("\\n", "\n")
    if "\\t" in cleaned:
        cleaned = cleaned.replace("\\t", "  ")
    if '\\"' in cleaned:
        cleaned = cleaned.replace('\\"', '"')

    # Ensure clean spacing before Markdown headings and collapse excessive blank lines
    cleaned = re.sub(r"([^\n])\n(#{2,4}\s)", r"\1\n\n\2", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return _sanitize_utf8(cleaned).strip()


def _parse_lead_decision(
    raw_text: str,
    reviews: dict[str, SpecialistReviewResult],
) -> LeadReviewDecision:
    json_candidate = _extract_json_block(raw_text)
    if json_candidate:
        try:
            data = json.loads(json_candidate)
            valid_agents = [
                a for a in data.get("reanalysis_agents", []) if a in ALL_SPECIALIST_AGENTS
            ]
            has_critical = bool(
                data.get("has_critical_findings")
                or any(r.has_critical_issues for r in reviews.values())
            )
            return LeadReviewDecision(
                approved=bool(data.get("approved", True)),
                needs_reanalysis=bool(data.get("needs_reanalysis", False)),
                reanalysis_agents=valid_agents,
                reanalysis_feedback=dict(data.get("reanalysis_feedback") or {}),
                has_critical_findings=has_critical,
                critical_summary=str(data.get("critical_summary") or ""),
                decision_reason=str(data.get("decision_reason") or "Lead Reviewer karar verdi."),
                audit_summary=str(data.get("audit_summary") or ""),
                final_pr_comment_markdown=_normalize_pr_markdown(
                    str(data.get("final_pr_comment_markdown") or "")
                ),
            )
        except Exception:
            pass

    # Resilient fallback if a free-tier LLM returns plain Markdown instead of strict JSON
    has_critical = any(r.has_critical_issues for r in reviews.values())
    fallback_md = _normalize_pr_markdown(
        raw_text.strip()
        or "\n\n".join(f"### {r.agent_name}\n{r.findings_markdown}" for r in reviews.values())
    )
    return LeadReviewDecision(
        approved=True,
        needs_reanalysis=False,
        has_critical_findings=has_critical,
        critical_summary="Uzman ajan raporlarında kritik bulgu tespit edildi." if has_critical else "",
        decision_reason="Lead ajan raporu üretti (serbest metin fallback ile onaylandı).",
        audit_summary="JSON parse edilemediği için serbest metin çıktı işlendi.",
        final_pr_comment_markdown=fallback_md,
    )


def build_review_workflow(
    settings: AppSettings,
    rag: RepositoryStandardsRAG,
    llm_factory: LLMClientFactory,
    github_service: GitHubPrCommentService,
    email_service: SmtpEmailService,
    checkpointer: BaseCheckpointSaver | None = None,
):
    """Build and compile the concurrent multi-agent LangGraph StateGraph."""

    specialist_models = {
        role: llm_factory.create_chat_model(role) for role in ALL_SPECIALIST_AGENTS
    }
    lead_model = llm_factory.create_chat_model("lead")

    def dispatch_review(state: CodeReviewState) -> dict[str, Any]:
        """Prepare iteration counter and determine which specialist agents to fan out to."""
        current_iter = state.get("iteration", 0) + 1
        max_iter = state.get("max_iterations") or settings.max_reanalysis_iterations
        lead_decision = state.get("lead_decision")

        if current_iter == 1 or not lead_decision or not lead_decision.needs_reanalysis:
            targets: list[AgentCategory] = list(ALL_SPECIALIST_AGENTS)
            feedback: dict[str, str] = {}
            log_msg = (
                f"[Dispatch] İterasyon {current_iter}/{max_iter}: "
                f"4 uzman ajan paralel olarak başlatılıyor ({', '.join(targets)})."
            )
        else:
            targets = lead_decision.reanalysis_agents or list(ALL_SPECIALIST_AGENTS)
            feedback = dict(lead_decision.reanalysis_feedback or {})
            log_msg = (
                f"[Dispatch] Tekrar Analiz İterasyonu {current_iter}/{max_iter}: "
                f"Lead geri bildirimiyle yeniden çalıştırılan ajanlar -> {', '.join(targets)}."
            )

        return {
            "iteration": current_iter,
            "max_iterations": max_iter,
            "target_agents": targets,
            "reanalysis_feedback": feedback,
            "execution_log": [log_msg],
        }

    def fan_out_specialists(state: CodeReviewState) -> list[Send]:
        """Fan-out concurrently to each selected specialist agent using LangGraph Send API."""
        targets = state.get("target_agents") or list(ALL_SPECIALIST_AGENTS)
        return [Send(AGENT_NODE_MAP[role], state) for role in targets]

    def _make_specialist_node(category: AgentCategory):
        agent_name, system_prompt = _AGENT_META[category]
        model = specialist_models[category]
        prompt_template = ChatPromptTemplate.from_messages(
            [
                SystemMessage(content=system_prompt),
                (
                    "human",
                    "İterasyon: {iteration}\n"
                    "Kaynak: {source_description}\n\n"
                    "### Repository Standartları (RAG)\n{standards_context}\n\n"
                    "{feedback_section}"
                    "### Git Diff\n```diff\n{diff}\n```",
                ),
            ]
        )
        chain = prompt_template | model

        def specialist_node(state: CodeReviewState) -> dict[str, Any]:
            started = time.perf_counter()
            req = state["request"]
            iteration = state.get("iteration", 1)
            feedback = (state.get("reanalysis_feedback") or {}).get(category, "")
            feedback_section = (
                f"### Lead Reviewer Tekrar Analiz Geri Bildirimi\n{feedback}\n\n"
                if feedback
                else ""
            )

            standards_context, cited_standards = rag.format_standards_context(
                agent_category=category,
                diff_text=req.diff,
                k=4,
            )

            response = chain.invoke(
                {
                    "iteration": iteration,
                    "source_description": _sanitize_utf8(req.source_description),
                    "standards_context": _sanitize_utf8(standards_context),
                    "feedback_section": _sanitize_utf8(feedback_section),
                    "diff": _sanitize_utf8(req.diff),
                }
            )
            elapsed = time.perf_counter() - started
            findings = _sanitize_utf8(str(response.content or "")).strip()
            has_critical = "critical" in findings.lower()

            result = SpecialistReviewResult(
                agent_name=agent_name,
                category=category,
                findings_markdown=findings,
                cited_standards=cited_standards,
                has_critical_issues=has_critical,
                iteration=iteration,
                duration_seconds=round(elapsed, 2),
            )
            log_msg = (
                f"[{agent_name}] İterasyon {iteration} tamamlandı ({elapsed:.2f}s) | "
                f"RAG standartları: {', '.join(cited_standards) or 'yok'} | "
                f"Kritik: {'EVET' if has_critical else 'Hayır'}"
            )
            return {
                "reviews": {category: result},
                "execution_log": [log_msg],
            }

        return specialist_node

    def aggregate_reviews(state: CodeReviewState) -> dict[str, Any]:
        """Fan-in barrier node that consolidates all specialist reports for the Lead Reviewer."""
        reviews = state.get("reviews") or {}
        sections: list[str] = []
        for role in ALL_SPECIALIST_AGENTS:
            res = reviews.get(role)
            if res is None:
                continue
            standards_str = ", ".join(res.cited_standards) if res.cited_standards else "Yok"
            sections.append(
                f"### {res.agent_name} (Kategori: {res.category} | İterasyon: {res.iteration} | "
                f"RAG: {standards_str})\n{res.findings_markdown}"
            )

        summary = "\n\n".join(sections)
        return {
            "aggregated_summary": summary,
            "execution_log": [
                f"[Aggregator] {len(reviews)} uzman ajanın raporu birleştirildi -> Lead Reviewer'a aktarılıyor."
            ],
        }

    lead_prompt = ChatPromptTemplate.from_messages(
        [
            SystemMessage(content=LEAD_REVIEWER_SYSTEM_PROMPT),
            (
                "human",
                "İterasyon: {iteration} / {max_iterations}\n"
                "Kalan Tekrar Analiz Hakkı: {remaining_iterations}\n"
                "Kaynak: {source_description}\n\n"
                "### Orijinal Git Diff\n```diff\n{diff}\n```\n\n"
                "### Uzman Ajan Raporları\n{aggregated_summary}",
            ),
        ]
    )
    lead_chain = lead_prompt | lead_model

    def lead_reviewer(state: CodeReviewState) -> dict[str, Any]:
        """Audits all specialist outputs, triggers re-analysis if needed, or issues final decision."""
        req = state["request"]
        reviews = state.get("reviews") or {}
        iteration = state.get("iteration", 1)
        max_iter = state.get("max_iterations") or settings.max_reanalysis_iterations
        remaining = max(0, max_iter - iteration)

        response = lead_chain.invoke(
            {
                "iteration": iteration,
                "max_iterations": max_iter,
                "remaining_iterations": remaining,
                "source_description": _sanitize_utf8(req.source_description),
                "diff": _sanitize_utf8(req.diff),
                "aggregated_summary": _sanitize_utf8(state.get("aggregated_summary", "")),
            }
        )
        decision = _parse_lead_decision(_sanitize_utf8(str(response.content or "")), reviews)

        # Enforce iteration cap so the workflow never enters an infinite loop
        if decision.needs_reanalysis and iteration >= max_iter:
            decision.needs_reanalysis = False
            decision.decision_reason = (
                f"{decision.decision_reason} (Maksimum tekrar analiz iterasyonuna ulaşıldı: {max_iter})"
            )

        human_required = bool(
            decision.approved and not decision.needs_reanalysis and decision.has_critical_findings
        )

        if decision.needs_reanalysis:
            status_label = f"TEKRAR ANALİZ ({', '.join(decision.reanalysis_agents)})"
        elif decision.approved and human_required:
            status_label = "LEAD ONAYLADI -> KRİTİK BULGU (HITL GEREKLİ)"
        elif decision.approved:
            status_label = "ONAYLANDI"
        else:
            status_label = "REDDEDİLDİ"

        return {
            "lead_decision": decision,
            "human_approval_required": human_required,
            "execution_log": [
                f"[LeadReviewer] İterasyon {iteration} kararı: {status_label} | {decision.decision_reason}"
            ],
        }

    def route_after_lead(
        state: CodeReviewState,
    ) -> Literal["dispatch_review", "human_approval", "post_pr_comment", "handle_rejection"]:
        decision = state.get("lead_decision")
        iteration = state.get("iteration", 1)
        max_iter = state.get("max_iterations") or settings.max_reanalysis_iterations

        if decision is None:
            return "handle_rejection"
        if decision.needs_reanalysis and iteration < max_iter:
            return "dispatch_review"
        if not decision.approved:
            return "handle_rejection"
        if decision.has_critical_findings:
            return "human_approval"
        return "post_pr_comment"

    def human_approval(state: CodeReviewState) -> dict[str, Any]:
        """Human-in-the-Loop checkpoint using LangGraph interrupt() for critical changes."""
        decision = state["lead_decision"]
        req = state["request"]

        interrupt_payload = {
            "type": "critical_change_human_approval",
            "message": (
                "PR incelemesinde KRİTİK bulgular tespit edildi. "
                "PR yorumunun yayınlanması ve sürecin devamı için insan onayı gerekiyor."
            ),
            "source": req.source_description,
            "critical_summary": decision.critical_summary if decision else "",
            "lead_audit_summary": decision.audit_summary if decision else "",
            "draft_pr_comment": decision.final_pr_comment_markdown if decision else "",
            "expected_resume_schema": {
                "approved": "bool (True = onayla ve PR yorumunu yayınla, False = reddet)",
                "reviewer": "str (opsiyonel onaylayan adı)",
                "notes": "str (opsiyonel insan notu)",
            },
        }

        resume_value = interrupt(interrupt_payload)

        if isinstance(resume_value, dict):
            human_approved = bool(resume_value.get("approved", False))
            reviewer = str(resume_value.get("reviewer") or "Human Reviewer")
            notes = str(resume_value.get("notes") or "")
        else:
            human_approved = bool(resume_value)
            reviewer = "Human Reviewer"
            notes = ""

        human_decision = HumanApprovalDecision(
            approved=human_approved,
            reviewer=reviewer,
            notes=notes,
        )
        verdict = "ONAYLANDI" if human_approved else "REDDEDİLDİ"
        return {
            "human_decision": human_decision,
            "execution_log": [
                f"[HumanInTheLoop] Karar: {verdict} (Onaylayan: {reviewer})"
                + (f" | Not: {notes}" if notes else "")
            ],
        }

    def route_after_human(
        state: CodeReviewState,
    ) -> Literal["post_pr_comment", "handle_rejection"]:
        human_decision = state.get("human_decision")
        if human_decision and human_decision.approved:
            return "post_pr_comment"
        return "handle_rejection"

    def post_pr_comment(state: CodeReviewState) -> dict[str, Any]:
        """Publish or simulate the approved Markdown review comment on GitHub PR."""
        req = state["request"]
        decision = state["lead_decision"]
        human = state.get("human_decision")

        body = decision.final_pr_comment_markdown if decision else ""
        if human and human.notes:
            body += f"\n\n---\n**👤 Human-in-the-Loop Onay Notu ({human.reviewer}):** {human.notes}"

        result = github_service.post_comment(
            owner=req.repository_owner,
            repo=req.repository_name,
            pull_request_number=req.pull_request_number,
            markdown_body=body,
        )
        return {
            "pr_comment_result": result,
            "execution_log": [f"[GitHubPrCommenter] {result.status_message}"],
        }

    def send_email_notification(state: CodeReviewState) -> dict[str, Any]:
        """Send or simulate SMTP email notification after PR comment step."""
        req = state["request"]
        decision = state["lead_decision"]
        pr_res = state.get("pr_comment_result")

        subject = (
            f"[AI Code Review] PR #{req.pull_request_number} ({req.repository_owner}/{req.repository_name})"
            if req.pull_request_number > 0 and req.repository_owner and req.repository_name
            else f"[AI Code Review] {req.source_description}"
        )
        email_res = email_service.send_review_email(
            subject=subject,
            markdown_body=decision.final_pr_comment_markdown if decision else "",
            pr_comment_url=pr_res.comment_url if pr_res else None,
        )
        return {
            "email_result": email_res,
            "final_status": "APPROVED_AND_PUBLISHED",
            "execution_log": [f"[EmailNotifier] {email_res.status_message}"],
        }

    def handle_rejection(state: CodeReviewState) -> dict[str, Any]:
        """Gracefully terminate when rejected by Lead Reviewer or Human-in-the-Loop."""
        human = state.get("human_decision")
        lead = state.get("lead_decision")
        if human is not None and not human.approved:
            reason = f"Human-in-the-Loop tarafından reddedildi ({human.reviewer}): {human.notes or 'Gerekçe belirtilmedi.'}"
            status = "REJECTED_BY_HUMAN"
        else:
            reason = lead.decision_reason if lead else "Lead Reviewer tarafından reddedildi."
            status = "REJECTED_BY_LEAD"

        return {
            "final_status": status,
            "execution_log": [f"[RejectionHandler] Workflow sonlandırıldı ({status}): {reason}"],
        }

    graph = StateGraph(CodeReviewState)
    graph.add_node("dispatch_review", dispatch_review)
    for role, node_name in AGENT_NODE_MAP.items():
        graph.add_node(node_name, _make_specialist_node(role))
    graph.add_node("aggregate_reviews", aggregate_reviews)
    graph.add_node("lead_reviewer", lead_reviewer)
    graph.add_node("human_approval", human_approval)
    graph.add_node("post_pr_comment", post_pr_comment)
    graph.add_node("send_email_notification", send_email_notification)
    graph.add_node("handle_rejection", handle_rejection)

    graph.add_edge(START, "dispatch_review")
    graph.add_conditional_edges("dispatch_review", fan_out_specialists, list(AGENT_NODE_MAP.values()))
    for node_name in AGENT_NODE_MAP.values():
        graph.add_edge(node_name, "aggregate_reviews")
    graph.add_edge("aggregate_reviews", "lead_reviewer")
    graph.add_conditional_edges(
        "lead_reviewer",
        route_after_lead,
        {
            "dispatch_review": "dispatch_review",
            "human_approval": "human_approval",
            "post_pr_comment": "post_pr_comment",
            "handle_rejection": "handle_rejection",
        },
    )
    graph.add_conditional_edges(
        "human_approval",
        route_after_human,
        {
            "post_pr_comment": "post_pr_comment",
            "handle_rejection": "handle_rejection",
        },
    )
    graph.add_edge("post_pr_comment", "send_email_notification")
    graph.add_edge("send_email_notification", END)
    graph.add_edge("handle_rejection", END)

    return graph.compile(checkpointer=checkpointer)
