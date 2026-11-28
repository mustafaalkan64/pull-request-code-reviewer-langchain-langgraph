"""FastAPI REST API for externally invoking and resuming the LangGraph PR Code Reviewer."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from langgraph.types import Command
from pydantic import BaseModel, Field

from code_review_agents.config import AppSettings
from code_review_agents.models import CodeReviewRequest
from code_review_agents.rag import RepositoryStandardsRAG
from code_review_agents.services import (
    GitDiffProvider,
    GitHubPrCommentService,
    LLMClientFactory,
    SmtpEmailService,
)
from code_review_agents.workflow import build_review_workflow, create_sqlite_checkpointer


class StartReviewPayload(BaseModel):
    diff: str | None = Field(
        default=None,
        description="İncelenecek ham git diff metni. Boş bırakılırsa diff_source kullanılır.",
    )
    diff_source: Literal["Auto", "LocalGit", "GitHubPr", "Sample"] = Field(
        default="Sample",
        description="diff verilmediğinde kullanılacak kaynak.",
    )
    source_description: str | None = Field(
        default=None,
        description="Opsiyonel kaynak açıklaması (ör. 'PR #42 - UserController').",
    )
    repository_owner: str = Field(default="", description="GitHub repo sahibi (org veya user).")
    repository_name: str = Field(default="", description="GitHub repo adı.")
    pull_request_number: int = Field(default=0, description="GitHub PR numarası.")
    thread_id: str | None = Field(
        default=None,
        description="Checkpointing için özel thread ID (boşsa otomatik üretilir).",
    )
    mock: bool | None = Field(
        default=None,
        description="True ise harici LLM API'si olmadan yerel mock modda çalışır.",
    )


class ResumeReviewPayload(BaseModel):
    approved: bool = Field(
        ...,
        description="Human-in-the-Loop kararı: True = onayla ve PR yorumunu yayınla, False = reddet.",
    )
    reviewer: str = Field(default="API Human Reviewer", description="Kararı veren kişi.")
    notes: str = Field(default="", description="İnceleme notu.")
    mock: bool | None = Field(default=None, description="Opsiyonel mock LLM override.")


class ReviewResponse(BaseModel):
    thread_id: str
    status: str
    iteration: int
    max_iterations: int
    human_approval_required: bool
    interrupt_payload: dict[str, Any] | None = None
    reviews: dict[str, Any] = Field(default_factory=dict)
    lead_decision: dict[str, Any] | None = None
    human_decision: dict[str, Any] | None = None
    pr_comment_result: dict[str, Any] | None = None
    email_result: dict[str, Any] | None = None
    execution_log: list[str] = Field(default_factory=list)


def _serialize_model(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump()
    if isinstance(value, dict):
        return {k: _serialize_model(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_serialize_model(v) for v in value]
    return value


def _build_review_response(thread_id: str, result: dict[str, Any]) -> ReviewResponse:
    interrupt_payload: dict[str, Any] | None = None
    if "__interrupt__" in result and result["__interrupt__"]:
        interrupt_obj = result["__interrupt__"][0]
        raw_val = getattr(interrupt_obj, "value", interrupt_obj)
        interrupt_payload = raw_val if isinstance(raw_val, dict) else {"message": str(raw_val)}
        status = "PAUSED_FOR_HUMAN_APPROVAL"
    else:
        status = str(result.get("final_status") or "IN_PROGRESS")

    return ReviewResponse(
        thread_id=thread_id,
        status=status,
        iteration=int(result.get("iteration") or 0),
        max_iterations=int(result.get("max_iterations") or 0),
        human_approval_required=bool(result.get("human_approval_required", False)),
        interrupt_payload=interrupt_payload,
        reviews=_serialize_model(result.get("reviews") or {}),
        lead_decision=_serialize_model(result.get("lead_decision")),
        human_decision=_serialize_model(result.get("human_decision")),
        pr_comment_result=_serialize_model(result.get("pr_comment_result")),
        email_result=_serialize_model(result.get("email_result")),
        execution_log=list(result.get("execution_log") or []),
    )


def create_app(settings_override: AppSettings | None = None) -> FastAPI:
    load_dotenv()

    app = FastAPI(
        title="LangGraph Multi-Agent PR Code Reviewer API",
        version="0.1.0",
        description=(
            "4 paralel uzman ajan (Security, Code Quality, Architecture, Test), "
            "RAG tabanlı repository standartları, Lead Reviewer tekrar analiz döngüsü, "
            "Human-in-the-Loop (`interrupt`) ve SQLite Checkpointing destekli REST API."
        ),
    )

    def _get_settings(mock_override: bool | None = None) -> AppSettings:
        cfg = settings_override.model_copy(deep=True) if settings_override else AppSettings()
        if mock_override is True:
            cfg.llm_mode = "mock"
        elif mock_override is False:
            cfg.llm_mode = "live"
        return cfg

    def _build_graph(cfg: AppSettings):
        rag = RepositoryStandardsRAG(standards_dir=cfg.resolve_standards_path())
        llm_factory = LLMClientFactory(cfg)
        github_service = GitHubPrCommentService(cfg)
        email_service = SmtpEmailService(cfg)
        checkpointer, conn = create_sqlite_checkpointer(cfg.checkpoint_db_path)
        compiled = build_review_workflow(
            settings=cfg,
            rag=rag,
            llm_factory=llm_factory,
            github_service=github_service,
            email_service=email_service,
            checkpointer=checkpointer,
        )
        return compiled, rag, conn

    @app.get("/health", tags=["System"])
    def health() -> dict[str, Any]:
        cfg = _get_settings()
        rag = RepositoryStandardsRAG(standards_dir=cfg.resolve_standards_path())
        return {
            "status": "ok",
            "llm_mode": "mock" if cfg.should_use_mock_llm() else "live",
            "llm_model": cfg.llm_model,
            "rag_indexed_chunks": rag.indexed_chunks,
            "standards_dir": str(cfg.resolve_standards_path()),
            "checkpoint_db_path": cfg.checkpoint_db_path,
        }

    @app.get("/api/v1/diagram", tags=["Workflow"])
    def get_diagram() -> dict[str, str]:
        cfg = _get_settings(mock_override=True)
        graph, _, conn = _build_graph(cfg)
        try:
            return {"mermaid": graph.get_graph().draw_mermaid()}
        finally:
            conn.close()

    @app.post("/api/v1/reviews", response_model=ReviewResponse, tags=["Reviews"])
    def start_review(payload: StartReviewPayload) -> ReviewResponse:
        cfg = _get_settings(mock_override=payload.mock)
        if payload.repository_owner:
            cfg.github_owner = payload.repository_owner
        if payload.repository_name:
            cfg.github_repo = payload.repository_name
        if payload.pull_request_number > 0:
            cfg.github_pr_number = payload.pull_request_number

        thread_id = payload.thread_id or f"pr-review-{uuid.uuid4().hex[:8]}"

        if payload.diff and payload.diff.strip():
            diff_text = payload.diff
            source_desc = payload.source_description or "External API Request Diff"
        else:
            diff_provider = GitDiffProvider(cfg)
            try:
                diff_text, source_desc = diff_provider.get_diff(mode_override=payload.diff_source)
            except Exception as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            if payload.source_description:
                source_desc = payload.source_description

        request_model = CodeReviewRequest(
            diff=diff_text,
            source_description=source_desc,
            repository_owner=cfg.github_owner,
            repository_name=cfg.github_repo,
            pull_request_number=cfg.github_pr_number,
        )

        graph, _, conn = _build_graph(cfg)
        try:
            config = {"configurable": {"thread_id": thread_id}}
            result = graph.invoke(
                {
                    "request": request_model,
                    "iteration": 0,
                    "max_iterations": cfg.max_reanalysis_iterations,
                    "reviews": {},
                    "execution_log": [],
                },
                config=config,
            )
            return _build_review_response(thread_id, result)
        except Exception as exc:
            err_text = str(exc)
            status_code = 429 if "429" in err_text or "RateLimit" in type(exc).__name__ else 502
            raise HTTPException(
                status_code=status_code,
                detail=f"LLM / Workflow yürütme hatası ({type(exc).__name__}): {err_text}",
            ) from exc
        finally:
            conn.close()

    @app.get("/api/v1/reviews/{thread_id}", response_model=ReviewResponse, tags=["Reviews"])
    def get_review_status(thread_id: str) -> ReviewResponse:
        cfg = _get_settings(mock_override=True)
        graph, _, conn = _build_graph(cfg)
        try:
            config = {"configurable": {"thread_id": thread_id}}
            snapshot = graph.get_state(config)
            if not snapshot or not snapshot.values:
                raise HTTPException(
                    status_code=404,
                    detail=f"'{thread_id}' için kayıtlı checkpoint bulunamadı.",
                )
            vals = dict(snapshot.values)
            resp = _build_review_response(thread_id, vals)
            if snapshot.next and "human_approval" in snapshot.next:
                resp.status = "PAUSED_FOR_HUMAN_APPROVAL"
            return resp
        finally:
            conn.close()

    @app.post("/api/v1/reviews/{thread_id}/resume", response_model=ReviewResponse, tags=["Reviews"])
    def resume_review(thread_id: str, payload: ResumeReviewPayload) -> ReviewResponse:
        cfg = _get_settings(mock_override=payload.mock)
        graph, _, conn = _build_graph(cfg)
        try:
            config = {"configurable": {"thread_id": thread_id}}
            snapshot = graph.get_state(config)
            if not snapshot or not snapshot.values:
                raise HTTPException(
                    status_code=404,
                    detail=f"'{thread_id}' için kayıtlı checkpoint bulunamadı.",
                )
            if not snapshot.next:
                raise HTTPException(
                    status_code=409,
                    detail=f"'{thread_id}' zaten tamamlanmış durumda ({snapshot.values.get('final_status')}).",
                )

            result = graph.invoke(
                Command(
                    resume={
                        "approved": payload.approved,
                        "reviewer": payload.reviewer,
                        "notes": payload.notes,
                    }
                ),
                config=config,
            )
            return _build_review_response(thread_id, result)
        finally:
            conn.close()

    return app


app = create_app()
