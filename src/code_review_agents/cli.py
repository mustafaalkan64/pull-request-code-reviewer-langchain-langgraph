"""CLI entrypoint for running, inspecting, and resuming the LangGraph PR review workflow."""

from __future__ import annotations

import argparse
import sys
import uuid
from typing import Any

from dotenv import load_dotenv
from langgraph.types import Command
from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.table import Table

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

console = Console()


def _build_runtime(settings: AppSettings):
    rag = RepositoryStandardsRAG(standards_dir=settings.resolve_standards_path())
    llm_factory = LLMClientFactory(settings)
    github_service = GitHubPrCommentService(settings)
    email_service = SmtpEmailService(settings)
    checkpointer, conn = create_sqlite_checkpointer(settings.checkpoint_db_path)
    app = build_review_workflow(
        settings=settings,
        rag=rag,
        llm_factory=llm_factory,
        github_service=github_service,
        email_service=email_service,
        checkpointer=checkpointer,
    )
    return app, rag, conn


def _print_execution_log(state_values: dict[str, Any]) -> None:
    logs = state_values.get("execution_log") or []
    if not logs:
        return
    table = Table(title="Workflow Execution Trace", show_header=True, header_style="bold cyan")
    table.add_column("#", style="dim", width=4)
    table.add_column("Event")
    for idx, entry in enumerate(logs, start=1):
        table.add_row(str(idx), entry)
    console.print(table)


def _print_final_summary(thread_id: str, state_values: dict[str, Any]) -> None:
    _print_execution_log(state_values)

    final_status = state_values.get("final_status", "UNKNOWN")
    lead_decision = state_values.get("lead_decision")
    human_decision = state_values.get("human_decision")
    pr_res = state_values.get("pr_comment_result")
    email_res = state_values.get("email_result")
    iteration = state_values.get("iteration", 1)

    summary_lines = [
        f"**Thread ID:** `{thread_id}`",
        f"**Final Status:** `{final_status}`",
        f"**Toplam İterasyon:** `{iteration}`",
        f"**Lead Kararı:** `{'ONAYLANDI' if (lead_decision and lead_decision.approved) else 'REDDEDİLDİ'}`",
    ]
    if human_decision is not None:
        summary_lines.append(
            f"**Human-in-the-Loop:** `{'ONAYLANDI' if human_decision.approved else 'REDDEDİLDİ'}` "
            f"({human_decision.reviewer})"
        )
    if pr_res is not None:
        summary_lines.append(f"**GitHub PR:** {pr_res.status_message}")
    if email_res is not None:
        summary_lines.append(f"**E-posta:** {email_res.status_message}")

    console.print(
        Panel(
            Markdown("\n\n".join(summary_lines)),
            title="Workflow Final Raporu",
            border_style="green" if final_status == "APPROVED_AND_PUBLISHED" else "yellow",
        )
    )

    if lead_decision and lead_decision.final_pr_comment_markdown and final_status == "APPROVED_AND_PUBLISHED":
        console.print(
            Panel(
                Markdown(lead_decision.final_pr_comment_markdown),
                title="Nihai GitHub PR Yorumu (Markdown)",
                border_style="blue",
            )
        )


def _handle_interrupt_interactive(
    app,
    config: dict[str, Any],
    thread_id: str,
    interrupt_payload: dict[str, Any],
    non_interactive: bool,
    auto_approve: bool,
) -> None:
    console.print(
        Panel(
            f"[bold red]⚠️ HUMAN-IN-THE-LOOP ONAYI GEREKLİ[/bold red]\n\n"
            f"[bold]Kaynak:[/bold] {interrupt_payload.get('source', '-')}\n"
            f"[bold]Kritik Özet:[/bold] {interrupt_payload.get('critical_summary', '-')}\n"
            f"[bold]Lead Denetim Özeti:[/bold] {interrupt_payload.get('lead_audit_summary', '-')}\n\n"
            f"[bold]Checkpoint Thread ID:[/bold] [cyan]{thread_id}[/cyan]",
            title="Kritik Değişiklik — Workflow Duraklatıldı (Checkpointed)",
            border_style="red",
        )
    )

    if auto_approve:
        console.print("[yellow]--auto-approve aktif: Human-in-the-Loop otomatik onaylanıyor...[/yellow]")
        result = app.invoke(
            Command(
                resume={
                    "approved": True,
                    "reviewer": "Auto-Approve Demo",
                    "notes": "Kritik bulgular incelendi ve PR yorumu yayınlanması onaylandı.",
                }
            ),
            config=config,
        )
        _print_final_summary(thread_id, result)
        return

    if non_interactive or not sys.stdin.isatty():
        console.print(
            Panel(
                f"Workflow SQLite checkpoint'e kaydedildi ve duraklatıldı.\n\n"
                f"Devam etmek için:\n"
                f"  [bold green]uv run pr-reviewer resume --thread-id {thread_id} --decision approve --notes \"İncelendi\"[/bold green]\n"
                f"Reddetmek için:\n"
                f"  [bold red]uv run pr-reviewer resume --thread-id {thread_id} --decision reject --notes \"Önce SQLi düzeltilmeli\"[/bold red]",
                title="Kaldığı Yerden Devam Etme (Checkpointing)",
                border_style="cyan",
            )
        )
        return

    answer = console.input("\n[bold yellow]PR yorumunun yayınlanmasını onaylıyor musunuz? [e/h]: [/bold yellow]").strip().lower()
    approved = answer in {"e", "evet", "y", "yes"}
    notes = console.input("[bold]İnsan inceleme notu (opsiyonel): [/bold]").strip()

    result = app.invoke(
        Command(resume={"approved": approved, "reviewer": "CLI Human Reviewer", "notes": notes}),
        config=config,
    )
    _print_final_summary(thread_id, result)


def cmd_run(args: argparse.Namespace) -> int:
    load_dotenv()
    settings = AppSettings()
    if args.mock:
        settings.llm_mode = "mock"
    if args.diff_source:
        settings.diff_source = args.diff_source

    thread_id = args.thread_id or f"pr-review-{uuid.uuid4().hex[:8]}"
    diff_provider = GitDiffProvider(settings)
    diff_text, source_desc = diff_provider.get_diff(mode_override=args.diff_source)

    app, rag, conn = _build_runtime(settings)
    try:
        mode_str = "MOCK (Local Deterministic)" if settings.should_use_mock_llm() else f"LIVE ({settings.llm_model})"
        console.print(
            Panel(
                f"[bold]Thread ID:[/bold] {thread_id}\n"
                f"[bold]LLM Modu:[/bold] {mode_str}\n"
                f"[bold]Diff Kaynağı:[/bold] {source_desc} ({len(diff_text)} karakter)\n"
                f"[bold]RAG Standartları:[/bold] {rag.indexed_chunks} chunk indekslendi ({settings.resolve_standards_path()})\n"
                f"[bold]Checkpointer:[/bold] {settings.checkpoint_db_path}",
                title="LangGraph Multi-Agent PR Code Reviewer",
                border_style="magenta",
            )
        )

        request = CodeReviewRequest(
            diff=diff_text,
            source_description=source_desc,
            repository_owner=settings.github_owner,
            repository_name=settings.github_repo,
            pull_request_number=settings.github_pr_number,
        )
        config = {"configurable": {"thread_id": thread_id}}

        result = app.invoke(
            {
                "request": request,
                "iteration": 0,
                "max_iterations": settings.max_reanalysis_iterations,
                "reviews": {},
                "execution_log": [],
            },
            config=config,
        )

        if "__interrupt__" in result and result["__interrupt__"]:
            _print_execution_log(result)
            interrupt_obj = result["__interrupt__"][0]
            payload = getattr(interrupt_obj, "value", interrupt_obj)
            _handle_interrupt_interactive(
                app=app,
                config=config,
                thread_id=thread_id,
                interrupt_payload=payload if isinstance(payload, dict) else {"message": str(payload)},
                non_interactive=args.non_interactive,
                auto_approve=args.auto_approve,
            )
            return 0

        _print_final_summary(thread_id, result)
        return 0
    finally:
        conn.close()


def cmd_resume(args: argparse.Namespace) -> int:
    load_dotenv()
    settings = AppSettings()
    if args.mock:
        settings.llm_mode = "mock"

    app, _, conn = _build_runtime(settings)
    try:
        config = {"configurable": {"thread_id": args.thread_id}}
        snapshot = app.get_state(config)
        if not snapshot or not snapshot.values:
            console.print(f"[red]Hata: '{args.thread_id}' için checkpoint bulunamadı.[/red]")
            return 1

        approved = args.decision == "approve"
        console.print(
            f"[cyan]Checkpoint '{args.thread_id}' kaldığı yerden devam ettiriliyor "
            f"(Karar: {'ONAY' if approved else 'RED'})...[/cyan]"
        )
        result = app.invoke(
            Command(
                resume={
                    "approved": approved,
                    "reviewer": args.reviewer,
                    "notes": args.notes,
                }
            ),
            config=config,
        )
        _print_final_summary(args.thread_id, result)
        return 0
    finally:
        conn.close()


def cmd_status(args: argparse.Namespace) -> int:
    load_dotenv()
    settings = AppSettings()
    settings.llm_mode = "mock"
    app, _, conn = _build_runtime(settings)
    try:
        config = {"configurable": {"thread_id": args.thread_id}}
        snapshot = app.get_state(config)
        if not snapshot or not snapshot.values:
            console.print(f"[red]'{args.thread_id}' için kayıtlı checkpoint bulunamadı.[/red]")
            return 1

        vals = snapshot.values
        next_nodes = ", ".join(snapshot.next) if snapshot.next else "(Tamamlandı)"
        console.print(
            Panel(
                f"[bold]Thread ID:[/bold] {args.thread_id}\n"
                f"[bold]Sıradaki Node(lar):[/bold] {next_nodes}\n"
                f"[bold]İterasyon:[/bold] {vals.get('iteration', 0)} / {vals.get('max_iterations', 0)}\n"
                f"[bold]Final Status:[/bold] {vals.get('final_status', 'PAUSED / IN_PROGRESS')}\n"
                f"[bold]Tamamlanan Uzman Ajanlar:[/bold] {', '.join((vals.get('reviews') or {}).keys()) or '-'}",
                title="Checkpoint Durumu",
                border_style="cyan",
            )
        )
        _print_execution_log(vals)
        return 0
    finally:
        conn.close()


def cmd_diagram(_args: argparse.Namespace) -> int:
    load_dotenv()
    settings = AppSettings()
    settings.llm_mode = "mock"
    app, _, conn = _build_runtime(settings)
    try:
        mermaid = app.get_graph().draw_mermaid()
        console.print(Panel(mermaid, title="LangGraph Workflow Mermaid Diagram", border_style="green"))
        return 0
    finally:
        conn.close()


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    console.print(
        Panel(
            f"[bold]HTTP Server:[/bold] http://{args.host}:{args.port}\n"
            f"[bold]Swagger UI:[/bold]  http://{args.host}:{args.port}/docs\n"
            f"[bold]Health:[/bold]      http://{args.host}:{args.port}/health",
            title="LangGraph PR Code Reviewer API Başlatılıyor",
            border_style="green",
        )
    )
    uvicorn.run(
        "code_review_agents.api:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pr-reviewer",
        description="LangChain & LangGraph Multi-Agent PR Code Reviewer",
    )
    subparsers = parser.add_subparsers(dest="command")

    run_p = subparsers.add_parser("run", help="Yeni bir PR code review workflow'u başlat")
    run_p.add_argument("--thread-id", default="", help="Checkpointing için özel thread ID")
    run_p.add_argument(
        "--diff-source",
        default="",
        choices=["", "Auto", "LocalGit", "GitHubPr", "Sample"],
        help="Diff kaynağı seçimi",
    )
    run_p.add_argument("--mock", action="store_true", help="Harici API olmadan yerel mock LLM ile çalıştır")
    run_p.add_argument(
        "--non-interactive",
        action="store_true",
        help="HITL noktasında duraklatıp çık (sonradan resume ile devam edilir)",
    )
    run_p.add_argument(
        "--auto-approve",
        action="store_true",
        help="HITL onayını otomatik olarak ver (demo/CI için)",
    )
    run_p.set_defaults(func=cmd_run)

    resume_p = subparsers.add_parser("resume", help="Duraklatılmış checkpoint'i HITL kararıyla devam ettir")
    resume_p.add_argument("--thread-id", required=True, help="Devam ettirilecek thread ID")
    resume_p.add_argument("--decision", required=True, choices=["approve", "reject"], help="İnsan kararı")
    resume_p.add_argument("--reviewer", default="Human Reviewer", help="Onaylayan/reddeden kişi")
    resume_p.add_argument("--notes", default="", help="İnceleme notu")
    resume_p.add_argument("--mock", action="store_true", help="Mock LLM modunda devam et")
    resume_p.set_defaults(func=cmd_resume)

    status_p = subparsers.add_parser("status", help="Kayıtlı checkpoint durumunu görüntüle")
    status_p.add_argument("--thread-id", required=True, help="İncelenecek thread ID")
    status_p.set_defaults(func=cmd_status)

    diag_p = subparsers.add_parser("diagram", help="LangGraph Mermaid diyagramını yazdır")
    diag_p.set_defaults(func=cmd_diagram)

    serve_p = subparsers.add_parser("serve", help="REST API sunucusunu (FastAPI + Uvicorn) ayağa kaldır")
    serve_p.add_argument("--host", default="127.0.0.1", help="Bind edilecek host (varsayılan: 127.0.0.1)")
    serve_p.add_argument("--port", type=int, default=8000, help="Port numarası (varsayılan: 8000)")
    serve_p.add_argument("--reload", action="store_true", help="Geliştirme için auto-reload")
    serve_p.set_defaults(func=cmd_serve)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        args = parser.parse_args(["run"])
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
