"""End-to-end tests for RAG, concurrent agents, re-analysis loop, HITL interrupt, and SQLite checkpointing."""

from __future__ import annotations

from pathlib import Path

from langgraph.types import Command

from code_review_agents.config import AppSettings
from code_review_agents.models import CodeReviewRequest
from code_review_agents.rag import RepositoryStandardsRAG
from code_review_agents.services import (
    SAMPLE_DIFF,
    GitHubPrCommentService,
    LLMClientFactory,
    SmtpEmailService,
)
from code_review_agents.workflow import build_review_workflow, create_sqlite_checkpointer
from code_review_agents.workflow.graph import _normalize_pr_markdown, _sanitize_utf8

REPO_ROOT = Path(__file__).resolve().parents[1]
STANDARDS_DIR = REPO_ROOT / "standards"


def _make_settings(tmp_path: Path) -> AppSettings:
    return AppSettings(
        LLM_MODE="mock",
        GITHUB_DRY_RUN=True,
        SMTP_DRY_RUN=True,
        STANDARDS_DIR=str(STANDARDS_DIR),
        CHECKPOINT_DB_PATH=str(tmp_path / "checkpoints.db"),
        MAX_REANALYSIS_ITERATIONS=2,
    )


def test_normalize_pr_markdown_unescapes_newlines_and_unicode() -> None:
    raw = r'\uD83E\uDD16 AI Code Review\n\n### \uD83D\uDD12 Güvenlik\n- Eklenen \"dfdfd\" temiz.'
    normalized = _normalize_pr_markdown(raw)
    assert "\\n" not in normalized
    assert "\\u" not in normalized
    assert '\\"' not in normalized
    assert "🤖 AI Code Review" in normalized
    assert "🔒 Güvenlik" in normalized
    assert "\n\n### 🔒 Güvenlik\n- Eklenen \"dfdfd\" temiz." in normalized


def test_sanitize_utf8_removes_lone_surrogates() -> None:
    from code_review_agents.agents import (
        ARCHITECTURE_SYSTEM_PROMPT,
        CODE_QUALITY_SYSTEM_PROMPT,
        LEAD_REVIEWER_SYSTEM_PROMPT,
        SECURITY_SYSTEM_PROMPT,
        TEST_SYSTEM_PROMPT,
    )

    for prompt in (
        SECURITY_SYSTEM_PROMPT,
        CODE_QUALITY_SYSTEM_PROMPT,
        ARCHITECTURE_SYSTEM_PROMPT,
        TEST_SYSTEM_PROMPT,
        LEAD_REVIEWER_SYSTEM_PROMPT,
    ):
        # Every system prompt must be 100% valid UTF-8 with zero lone surrogates
        assert prompt.encode("utf-8")

    broken = "Güvenlik \ud83d raporu ve geçerli çift \ud83d\udd12"
    cleaned = _sanitize_utf8(broken)
    # Must encode cleanly as UTF-8 without UnicodeEncodeError
    encoded = cleaned.encode("utf-8")
    assert b"venlik" in encoded
    assert "🔒" in cleaned


def test_rag_indexes_and_retrieves_role_standards() -> None:
    rag = RepositoryStandardsRAG(standards_dir=STANDARDS_DIR)
    assert rag.indexed_chunks >= 4

    sec_ctx, sec_cited = rag.format_standards_context("security", SAMPLE_DIFF, k=4)
    assert "SEC-001" in sec_ctx or "SQL Injection" in sec_ctx
    assert any(code.startswith("SEC-") for code in sec_cited)

    arch_ctx, arch_cited = rag.format_standards_context("architecture", SAMPLE_DIFF, k=4)
    assert "ARCH-" in arch_ctx
    assert any(code.startswith("ARCH-") for code in arch_cited)

    test_ctx, test_cited = rag.format_standards_context("test", SAMPLE_DIFF, k=4)
    assert "TEST-" in test_ctx
    assert any(code.startswith("TEST-") for code in test_cited)


def test_concurrent_agents_reanalysis_hitl_and_checkpoint_resume_approve(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    rag = RepositoryStandardsRAG(standards_dir=STANDARDS_DIR)
    llm_factory = LLMClientFactory(settings)
    github_service = GitHubPrCommentService(settings)
    email_service = SmtpEmailService(settings)

    saver, conn = create_sqlite_checkpointer(settings.checkpoint_db_path)
    try:
        app = build_review_workflow(
            settings=settings,
            rag=rag,
            llm_factory=llm_factory,
            github_service=github_service,
            email_service=email_service,
            checkpointer=saver,
        )
        thread_id = "test-hitl-approve-001"
        config = {"configurable": {"thread_id": thread_id}}

        request = CodeReviewRequest(
            diff=SAMPLE_DIFF,
            source_description="Unit Test Sample Diff",
            repository_owner="acme",
            repository_name="demo-repo",
            pull_request_number=42,
        )

        # 1. Initial run: 4 concurrent agents -> Lead triggers re-analysis for Security ->
        #    Security re-runs on iteration 2 -> Lead approves with critical findings -> pauses at HITL interrupt!
        paused = app.invoke(
            {"request": request, "iteration": 0, "max_iterations": 2, "reviews": {}, "execution_log": []},
            config=config,
        )

        assert "__interrupt__" in paused
        assert paused["iteration"] == 2
        assert set(paused["reviews"].keys()) == {"security", "code_quality", "architecture", "test"}
        assert paused["reviews"]["security"].iteration == 2
        assert "SEC-003" in paused["reviews"]["security"].findings_markdown
        assert paused["human_approval_required"] is True
    finally:
        conn.close()

    # 2. Re-open a brand new SQLite connection & compiled graph to prove real checkpoint persistence!
    saver2, conn2 = create_sqlite_checkpointer(settings.checkpoint_db_path)
    try:
        app2 = build_review_workflow(
            settings=settings,
            rag=rag,
            llm_factory=llm_factory,
            github_service=github_service,
            email_service=email_service,
            checkpointer=saver2,
        )
        config = {"configurable": {"thread_id": "test-hitl-approve-001"}}
        snapshot = app2.get_state(config)
        assert "human_approval" in snapshot.next

        resumed = app2.invoke(
            Command(resume={"approved": True, "reviewer": "Tech Lead", "notes": "Onaylandı, PR'a basılabilir."}),
            config=config,
        )

        assert "__interrupt__" not in resumed
        assert resumed["final_status"] == "APPROVED_AND_PUBLISHED"
        assert resumed["human_decision"].approved is True
        assert resumed["pr_comment_result"] is not None
        assert "DRY-RUN" in resumed["pr_comment_result"].status_message
        assert resumed["email_result"] is not None
    finally:
        conn2.close()


def test_hitl_rejection_stops_publishing(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    rag = RepositoryStandardsRAG(standards_dir=STANDARDS_DIR)
    saver, conn = create_sqlite_checkpointer(settings.checkpoint_db_path)
    try:
        app = build_review_workflow(
            settings=settings,
            rag=rag,
            llm_factory=LLMClientFactory(settings),
            github_service=GitHubPrCommentService(settings),
            email_service=SmtpEmailService(settings),
            checkpointer=saver,
        )
        config = {"configurable": {"thread_id": "test-hitl-reject-002"}}
        request = CodeReviewRequest(diff=SAMPLE_DIFF, source_description="Reject Test")

        paused = app.invoke(
            {"request": request, "iteration": 0, "max_iterations": 2, "reviews": {}, "execution_log": []},
            config=config,
        )
        assert "__interrupt__" in paused

        resumed = app.invoke(
            Command(resume={"approved": False, "reviewer": "Security Lead", "notes": "Önce düzeltme gerekli."}),
            config=config,
        )
        assert resumed["final_status"] == "REJECTED_BY_HUMAN"
        assert resumed.get("pr_comment_result") is None
        assert resumed.get("email_result") is None
    finally:
        conn.close()


def test_clean_diff_skips_reanalysis_and_hitl(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    rag = RepositoryStandardsRAG(standards_dir=STANDARDS_DIR)
    saver, conn = create_sqlite_checkpointer(settings.checkpoint_db_path)
    try:
        app = build_review_workflow(
            settings=settings,
            rag=rag,
            llm_factory=LLMClientFactory(settings),
            github_service=GitHubPrCommentService(settings),
            email_service=SmtpEmailService(settings),
            checkpointer=saver,
        )
        clean_diff = (
            "diff --git a/src/utils/math.py b/src/utils/math.py\n"
            "+++ b/src/utils/math.py\n"
            "+def add(a: int, b: int) -> int:\n"
            "+    return a + b\n"
        )
        config = {"configurable": {"thread_id": "test-clean-diff-003"}}
        request = CodeReviewRequest(diff=clean_diff, source_description="Clean Diff")

        result = app.invoke(
            {"request": request, "iteration": 0, "max_iterations": 2, "reviews": {}, "execution_log": []},
            config=config,
        )
        assert "__interrupt__" not in result
        assert result["iteration"] == 1
        assert result["human_approval_required"] is False
        assert result["final_status"] == "APPROVED_AND_PUBLISHED"
    finally:
        conn.close()
