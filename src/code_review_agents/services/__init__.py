"""External integration services (Git diff, GitHub PR comments, SMTP, LLM factory)."""

from .email_notifier import SmtpEmailService
from .git_diff import SAMPLE_DIFF, GitDiffProvider
from .github_pr import GitHubPrCommentService
from .llm_factory import LLMClientFactory

__all__ = [
    "GitDiffProvider",
    "GitHubPrCommentService",
    "LLMClientFactory",
    "SAMPLE_DIFF",
    "SmtpEmailService",
]
