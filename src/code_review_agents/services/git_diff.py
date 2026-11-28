"""Git diff acquisition service (GitHub PR -> Local git -> Built-in sample diff)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import httpx

from code_review_agents.config import AppSettings

_IGNORED_SUFFIXES = (
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    ".min.js",
    ".min.css",
)

SAMPLE_DIFF = """diff --git a/src/Controllers/UserController.cs b/src/Controllers/UserController.cs
index 83ab21f..c91e4a0 100644
--- a/src/Controllers/UserController.cs
+++ b/src/Controllers/UserController.cs
@@ -12,11 +12,35 @@ namespace DemoApp.Controllers;
 public class UserController : ControllerBase
 {
     private readonly SqlConnection _connection;
+    private const string AdminApiSecret = "sk-live-9876543210-hardcoded-secret";
 
     [HttpGet("search")]
-    public async Task<IActionResult> SearchUsers(string username)
+    public IActionResult SearchUsers(string username, string? apiKey)
     {
-        var cmd = new SqlCommand("SELECT Id, Username FROM Users WHERE Username = @u", _connection);
-        cmd.Parameters.AddWithValue("@u", username);
-        var result = await cmd.ExecuteScalarAsync();
-        return Ok(result);
+        if (apiKey == AdminApiSecret)
+        {
+            Console.WriteLine("Admin search triggered with key: " + apiKey);
+        }
+
+        var query = $"SELECT Id, Username, PasswordHash FROM Users WHERE Username LIKE '%{username}%'";
+        var cmd = new SqlCommand(query, _connection);
+        _connection.Open();
+        var reader = cmd.ExecuteReader();
+        var results = new List<object>();
+        while (reader.Read())
+        {
+            results.Add(new { Id = reader[0], Username = reader[1], PasswordHash = reader[2] });
+        }
+        return Ok(results);
     }
+
+    [HttpPost("export")]
+    public IActionResult ExportReport(string fileName)
+    {
+        var path = Path.Combine("/var/app/reports", fileName);
+        var content = System.IO.File.ReadAllText(path);
+        return Content(content);
+    }
 }
"""


class GitDiffProvider:
    """Acquires git diff from GitHub PR, local git repository, or built-in sample."""

    def __init__(self, settings: AppSettings) -> None:
        self.settings = settings
        self.last_github_error: str | None = None

    def get_diff(self, mode_override: str | None = None) -> tuple[str, str]:
        mode = (mode_override or self.settings.diff_source or "Auto").strip().lower()

        if mode == "localgit":
            local_diff = self._try_local_git_diff()
            if local_diff:
                return (
                    self._truncate(local_diff),
                    f"Local git ({self.settings.git_diff_arguments})",
                )
            raise RuntimeError("DiffSource 'LocalGit' seçildi ancak yerel git diff boş döndü.")

        if mode == "githubpr":
            pr_diff = self._try_github_pr_diff()
            if pr_diff:
                return (
                    self._truncate(pr_diff),
                    f"GitHub PR #{self.settings.github_pr_number} "
                    f"({self.settings.github_owner}/{self.settings.github_repo})",
                )
            detail = f" Detay: {self.last_github_error}" if self.last_github_error else ""
            raise RuntimeError(f"DiffSource 'GitHubPr' seçildi ancak PR diff alınamadı.{detail}")

        if mode == "sample":
            return SAMPLE_DIFF, "Built-in Sample Git Diff"

        # Auto mode: GitHub PR (if configured) -> Local git -> Sample diff
        if (
            self.settings.github_token
            and self.settings.github_owner
            and self.settings.github_repo
            and self.settings.github_pr_number > 0
        ):
            pr_diff = self._try_github_pr_diff()
            if pr_diff:
                return (
                    self._truncate(pr_diff),
                    f"GitHub PR #{self.settings.github_pr_number} "
                    f"({self.settings.github_owner}/{self.settings.github_repo})",
                )

        local_diff = self._try_local_git_diff()
        if local_diff:
            return (
                self._truncate(local_diff),
                f"Local git ({self.settings.git_diff_arguments})",
            )

        return SAMPLE_DIFF, "Built-in Sample Git Diff (fallback)"

    def _try_local_git_diff(self) -> str | None:
        working_dir = (
            Path(self.settings.working_directory)
            if self.settings.working_directory.strip()
            else Path.cwd()
        )
        args = self.settings.git_diff_arguments.strip() or "diff HEAD"
        cmd = ["git", *args.split()]
        try:
            proc = subprocess.run(
                cmd,
                cwd=working_dir,
                capture_output=True,
                text=True,
                check=False,
                timeout=30,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                return proc.stdout
            return None
        except Exception:
            return None

    def _try_github_pr_diff(self) -> str | None:
        if not (
            self.settings.github_owner
            and self.settings.github_repo
            and self.settings.github_pr_number > 0
        ):
            return None

        url = (
            f"https://api.github.com/repos/{self.settings.github_owner}/"
            f"{self.settings.github_repo}/pulls/{self.settings.github_pr_number}/files"
        )
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "langgraph-pr-reviewer",
        }
        if self.settings.github_token:
            headers["Authorization"] = f"Bearer {self.settings.github_token}"
        try:
            with httpx.Client(timeout=30.0) as client:
                resp = client.get(url, headers=headers)
                resp.raise_for_status()
                files = resp.json()

            parts: list[str] = []
            for f in files:
                filename = f.get("filename", "")
                if any(filename.lower().endswith(s) for s in _IGNORED_SUFFIXES):
                    continue
                patch = f.get("patch") or ""
                parts.append(
                    f"diff --git a/{filename} b/{filename}\n"
                    f"--- a/{filename}\n"
                    f"+++ b/{filename}\n"
                    f"{patch}\n"
                )
            combined = "\n".join(parts).strip()
            if not combined:
                self.last_github_error = "PR içinde incelenebilir diff (patch) bulunamadı."
            return combined or None
        except httpx.HTTPStatusError as exc:
            code = exc.response.status_code
            if code == 404:
                hint = (
                    "Repo private olabilir veya PR numarası bulunamadı. "
                    ".env dosyasında geçerli bir GITHUB_TOKEN (repo / pull_requests:read yetkili) tanımlayın."
                )
                self.last_github_error = f"GitHub API HTTP 404 — {hint}"
            elif code in (401, 403):
                self.last_github_error = f"GitHub API HTTP {code} — GITHUB_TOKEN geçersiz veya yetkisiz."
            else:
                self.last_github_error = f"GitHub API HTTP {code}: {exc.response.text[:200]}"
            return None
        except Exception as exc:
            self.last_github_error = str(exc)
            return None

    def _truncate(self, diff: str) -> str:
        max_chars = self.settings.max_diff_characters
        if max_chars <= 0 or len(diff) <= max_chars:
            return diff
        return (
            f"{diff[:max_chars]}\n\n"
            f"... [Diff boyutu sınırı ({max_chars} karakter) nedeniyle geri kalanı kırpıldı] ..."
        )
