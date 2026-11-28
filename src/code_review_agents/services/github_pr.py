"""GitHub Pull Request comment publisher with idempotent marker updates."""

from __future__ import annotations

import httpx

from code_review_agents.config import AppSettings
from code_review_agents.models import PrCommentResult

COMMENT_MARKER = "<!-- langgraph-code-review:ai-pr-review -->"


class GitHubPrCommentService:
    """Posts or updates the AI review comment on a GitHub Pull Request."""

    def __init__(self, settings: AppSettings) -> None:
        self.settings = settings

    def post_comment(
        self,
        owner: str,
        repo: str,
        pull_request_number: int,
        markdown_body: str,
    ) -> PrCommentResult:
        if self.settings.github_dry_run:
            target = (
                f"PR #{pull_request_number} ({owner}/{repo})"
                if owner and repo and pull_request_number > 0
                else "Sample PR"
            )
            return PrCommentResult(
                posted_to_github=False,
                comment_url=None,
                status_message=f"[DRY-RUN] GitHub {target} yorumu simüle edildi (gerçek gönderim kapalı).",
            )

        if not self.settings.github_token:
            raise ValueError(
                "GITHUB_TOKEN tanımlı değil. PR yorumu atmak için token girin veya GITHUB_DRY_RUN=true yapın."
            )
        if not owner or not repo or pull_request_number <= 0:
            raise ValueError("GitHub owner, repo ve pull_request_number geçerli olmalıdır.")

        body = (
            markdown_body
            if COMMENT_MARKER in markdown_body
            else f"{COMMENT_MARKER}\n{markdown_body}"
        )
        headers = {
            "Authorization": f"Bearer {self.settings.github_token}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "langgraph-pr-reviewer",
        }
        comments_url = (
            f"https://api.github.com/repos/{owner}/{repo}/issues/{pull_request_number}/comments"
        )

        with httpx.Client(timeout=30.0) as client:
            existing_resp = client.get(comments_url, headers=headers)
            existing_resp.raise_for_status()
            existing = existing_resp.json()

            bot_comment = next(
                (c for c in reversed(existing) if COMMENT_MARKER in (c.get("body") or "")),
                None,
            )
            if bot_comment is not None:
                update_url = (
                    f"https://api.github.com/repos/{owner}/{repo}/issues/comments/{bot_comment['id']}"
                )
                updated = client.patch(update_url, headers=headers, json={"body": body})
                updated.raise_for_status()
                html_url = updated.json().get("html_url")
                return PrCommentResult(
                    posted_to_github=True,
                    comment_url=html_url,
                    status_message=f"GitHub PR #{pull_request_number} mevcut AI yorumu güncellendi: {html_url}",
                )

            created = client.post(comments_url, headers=headers, json={"body": body})
            created.raise_for_status()
            html_url = created.json().get("html_url")
            return PrCommentResult(
                posted_to_github=True,
                comment_url=html_url,
                status_message=f"GitHub PR #{pull_request_number} yorumu başarıyla gönderildi: {html_url}",
            )
