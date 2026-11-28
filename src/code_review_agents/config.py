"""Configuration models loaded from environment variables and .env."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class AppSettings(BaseSettings):
    """Application settings mirroring github-pr-commenter-maf-project with LangGraph extensions."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # LLM / NVIDIA NIM / OpenRouter / OpenAI / Groq / Any OpenAI-compatible provider
    llm_api_key: str = Field(default="", alias="LLM_API_KEY")
    nvidia_api_key: str = Field(default="", alias="NVIDIA_API_KEY")
    openrouter_api_key: str = Field(default="", alias="OPENROUTER_API_KEY")
    openai_api_key: str = Field(default="", alias="OPENAI_API_KEY")
    groq_api_key: str = Field(default="", alias="GROQ_API_KEY")
    llm_base_url: str = Field(default="https://openrouter.ai/api/v1", alias="LLM_BASE_URL")
    llm_model: str = Field(default="google/gemma-4-26b-a4b-it:free", alias="LLM_MODEL")
    security_model: str = Field(default="", alias="SECURITY_MODEL")
    code_quality_model: str = Field(default="", alias="CODE_QUALITY_MODEL")
    architecture_model: str = Field(default="", alias="ARCHITECTURE_MODEL")
    test_model: str = Field(default="", alias="TEST_MODEL")
    lead_model: str = Field(default="", alias="LEAD_MODEL")
    llm_mode: Literal["auto", "live", "mock"] = Field(default="auto", alias="LLM_MODE")
    llm_timeout_seconds: int = Field(default=120, alias="LLM_TIMEOUT_SECONDS")

    # GitHub
    github_token: str = Field(default="", alias="GITHUB_TOKEN")
    github_owner: str = Field(default="", alias="GITHUB_OWNER")
    github_repo: str = Field(default="", alias="GITHUB_REPO")
    github_pr_number: int = Field(default=0, alias="GITHUB_PR_NUMBER")
    github_dry_run: bool = Field(default=True, alias="GITHUB_DRY_RUN")

    # SMTP
    smtp_host: str = Field(default="smtp.gmail.com", alias="SMTP_HOST")
    smtp_port: int = Field(default=587, alias="SMTP_PORT")
    smtp_use_ssl: bool = Field(default=False, alias="SMTP_USE_SSL")
    smtp_username: str = Field(default="", alias="SMTP_USERNAME")
    smtp_password: str = Field(default="", alias="SMTP_PASSWORD")
    smtp_from_email: str = Field(default="", alias="SMTP_FROM_EMAIL")
    smtp_from_name: str = Field(default="AI Code Review Lead", alias="SMTP_FROM_NAME")
    smtp_to_email: str = Field(default="", alias="SMTP_TO_EMAIL")
    smtp_dry_run: bool = Field(default=True, alias="SMTP_DRY_RUN")

    # Review, RAG & Checkpointing
    diff_source: str = Field(default="Auto", alias="DIFF_SOURCE")
    git_diff_arguments: str = Field(default="diff HEAD", alias="GIT_DIFF_ARGUMENTS")
    working_directory: str = Field(default="", alias="WORKING_DIRECTORY")
    max_diff_characters: int = Field(default=60_000, alias="MAX_DIFF_CHARACTERS")
    max_reanalysis_iterations: int = Field(default=2, alias="MAX_REANALYSIS_ITERATIONS")
    standards_dir: str = Field(default="standards", alias="STANDARDS_DIR")
    checkpoint_db_path: str = Field(
        default=".checkpoints/review_workflow.db",
        alias="CHECKPOINT_DB_PATH",
    )

    def resolve_api_key(self) -> str:
        return (
            self.llm_api_key.strip()
            or self.nvidia_api_key.strip()
            or self.openrouter_api_key.strip()
            or self.openai_api_key.strip()
            or self.groq_api_key.strip()
        )

    def resolve_base_url(self) -> str:
        if self.llm_base_url != "https://openrouter.ai/api/v1":
            return self.llm_base_url
        key = self.resolve_api_key()
        if self.nvidia_api_key.strip() or key.startswith("nvapi-"):
            return "https://integrate.api.nvidia.com/v1"
        if self.groq_api_key.strip() or key.startswith("gsk_"):
            return "https://api.groq.com/openai/v1"
        if not self.openrouter_api_key.strip() and (
            self.openai_api_key.strip() or (key.startswith("sk-") and not key.startswith("sk-or-"))
        ):
            return "https://api.openai.com/v1"
        return self.llm_base_url

    def should_use_mock_llm(self) -> bool:
        if self.llm_mode == "mock":
            return True
        if self.llm_mode == "live":
            return False
        # auto: use live if an API key is configured, otherwise mock for local demos
        return not bool(self.resolve_api_key())

    def resolve_standards_path(self) -> Path:
        path = Path(self.standards_dir)
        if path.is_absolute():
            return path
        cwd_candidate = Path.cwd() / path
        if cwd_candidate.exists():
            return cwd_candidate
        # Fallback relative to repository root
        repo_root = Path(__file__).resolve().parents[2]
        return repo_root / path

    def model_for_agent(self, agent_key: str) -> str:
        overrides = {
            "security": self.security_model,
            "code_quality": self.code_quality_model,
            "architecture": self.architecture_model,
            "test": self.test_model,
            "lead": self.lead_model,
        }
        chosen = overrides.get(agent_key, "").strip()
        return chosen or self.llm_model
