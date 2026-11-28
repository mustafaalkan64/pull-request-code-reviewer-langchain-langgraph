"""LLM client factory supporting OpenRouter, OpenAI, and deterministic Mock ChatModel."""

from __future__ import annotations

import json
import random
import time
from typing import Any

import httpx
from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_openai import ChatOpenAI

from code_review_agents.config import AppSettings

DEFAULT_FREE_FALLBACKS: tuple[str, ...] = (
    "google/gemma-4-26b-a4b-it:free",
    "nvidia/nemotron-3.5-lightning:free",
    "google/gemma-4-31b-it:free",
    "inclusionai/ling-3.2-flash:free",
    "baidu/ernie-5.5-flash-preview:free",
    "openrouter/free",
)

_FALLBACK_STATUS_CODES = {429, 404, 502, 503, 504}


class OpenRouterFallbackTransport(httpx.HTTPTransport):
    """Mirrors OpenRouterFallbackHandler.cs: retries with jittered backoff across free fallback models on 429/5xx."""

    def __init__(self, base_url: str, configured_fallbacks: list[str] | None = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._is_openrouter = "openrouter.ai" in base_url.lower()
        self._configured_fallbacks = [m.strip() for m in (configured_fallbacks or []) if m.strip()]

    def _build_candidates(self, requested_model: str) -> list[str]:
        candidates: list[str] = []
        seen: set[str] = set()

        def add(model: str) -> None:
            key = model.strip().lower()
            if key and key not in seen:
                seen.add(key)
                candidates.append(model.strip())

        add(requested_model)
        for fb in self._configured_fallbacks:
            add(fb)

        is_free = self._is_openrouter and (
            requested_model.lower().endswith(":free")
            or requested_model.lower() == "openrouter/free"
        )
        if is_free:
            for fb in DEFAULT_FREE_FALLBACKS:
                add(fb)
        return candidates

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if request.method != "POST":
            return super().handle_request(request)

        raw_body = request.read()
        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except Exception:
            return super().handle_request(request)

        requested_model = payload.get("model") if isinstance(payload, dict) else None
        if not isinstance(requested_model, str) or not requested_model.strip():
            return super().handle_request(request)

        candidates = self._build_candidates(requested_model)
        if len(candidates) <= 1:
            return super().handle_request(request)

        for idx, candidate in enumerate(candidates):
            payload["model"] = candidate
            body_bytes = json.dumps(payload).encode("utf-8")
            headers = dict(request.headers)
            headers["content-length"] = str(len(body_bytes))
            attempt_req = httpx.Request(
                method=request.method,
                url=request.url,
                headers=headers,
                content=body_bytes,
            )
            response = super().handle_request(attempt_req)
            if response.status_code not in _FALLBACK_STATUS_CODES or idx == len(candidates) - 1:
                return response

            next_model = candidates[idx + 1]
            delay_s = 1.0 + random.uniform(0.3, 1.4) + (idx * 0.4)
            print(
                f"[OpenRouter] '{candidate}' HTTP {response.status_code} döndü. "
                f"{delay_s:.1f}s sonra yedek modele geçiliyor: '{next_model}'..."
            )
            response.close()
            time.sleep(delay_s)

        return super().handle_request(request)


class MockCodeReviewChatModel(BaseChatModel):
    """Deterministic LangChain BaseChatModel for offline/keyless execution and testing.

    Exercises the full LangChain + LangGraph pipeline (parallel fan-out, RAG context,
    Lead re-analysis loop, HITL interrupt, and SQLite checkpointing) without API calls.
    """

    role: str = "generic"

    @property
    def _llm_type(self) -> str:
        return f"mock-code-review-{self.role}"

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        prompt_text = "\n".join(str(m.content) for m in messages)
        content = self._build_response(prompt_text)
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=content))])

    def _build_response(self, prompt_text: str) -> str:
        lower = prompt_text.lower()
        is_reanalysis = "tekrar analiz geri bildirimi" in lower or "iterasyon: 2" in lower
        has_sql = "select id, username, passwordhash" in lower or "like '%{username}%'" in lower
        has_secret = "adminapisecret" in lower or "hardcoded-secret" in lower
        has_path_traversal = "path.combine" in lower and "filename" in lower
        has_sync_io = "executereader()" in lower or "readalltext(" in lower

        if self.role == "security":
            findings: list[str] = []
            if has_sql:
                findings.append(
                    "- **[CRITICAL] SQL Injection (`SEC-001`)**: `UserController.SearchUsers` içinde "
                    "`$\"SELECT Id, Username, PasswordHash FROM Users WHERE Username LIKE '%{username}%'\"` "
                    "string interpolation ile sorgu oluşturulmuş. Parametreli sorgu (`@username`) kullanılmalı."
                )
                findings.append(
                    "- **[CRITICAL] Sensitive Data Exposure (`SEC-004`)**: `PasswordHash` alanı veritabanından "
                    "çekilip doğrudan HTTP yanıtında döndürülüyor. Yanıttan kaldırılmalı."
                )
            if has_secret:
                findings.append(
                    "- **[CRITICAL] Hardcoded Secret & Secret Logging (`SEC-002`)**: `AdminApiSecret` kaynak koda "
                    "sabit yazılmış ve `Console.WriteLine` ile loglanıyor. Secret manager / env var kullanılmalı."
                )
            # On iteration 2 (re-analysis) or if explicitly asked, include Path Traversal finding
            if has_path_traversal and is_reanalysis:
                findings.append(
                    "- **[CRITICAL] Path Traversal & Missing Authorization (`SEC-003`, `SEC-005`)**: "
                    "`ExportReport(string fileName)` kullanıcı girdisini doğrulamadan `Path.Combine(\"/var/app/reports\", fileName)` "
                    "ile dosya okuyor (`../../etc/passwd` riski). Allowlist + `Path.GetFullPath` baz dizin doğrulaması ve `[Authorize]` eklenmeli."
                )
            if not findings:
                return "Kritik veya yüksek öncelikli güvenlik bulgusu tespit edilmedi."
            return "### Güvenlik Analizi Bulguları\n" + "\n".join(findings)

        if self.role == "code_quality":
            findings = []
            if has_sync_io:
                findings.append(
                    "- **[HIGH] Async -> Sync Regresyonu (`QUAL-001`)**: `SearchUsers` metodu `async Task<IActionResult>` "
                    "iken senkron `IActionResult` + `ExecuteReader()` haline getirilmiş; `ExportReport` ise `File.ReadAllText` kullanıyor. "
                    "`ExecuteReaderAsync` ve `File.ReadAllTextAsync` kullanılmalı."
                )
                findings.append(
                    "- **[HIGH] Resource Leak / Disposable Eksikliği (`QUAL-002`)**: `SqlCommand` ve `SqlDataReader` "
                    "`using` bloğu içinde yönetilmiyor; bağlantı ve reader sızıntısı oluşur."
                )
            if has_secret:
                findings.append(
                    "- **[MEDIUM] Debug Log & Code Smell (`QUAL-003`)**: `Console.WriteLine` ile üretim kodunda konsola çıktı basılıyor; "
                    "yapısal `ILogger` kullanılmalı ve `username`/`fileName` için guard clause (`QUAL-004`) eklenmeli."
                )
            if not findings:
                return "Kod kalitesi açısından kayda değer bir ihlal tespit edilmedi."
            return "### Kod Kalitesi Bulguları\n" + "\n".join(findings)

        if self.role == "architecture":
            findings = []
            if has_sql or has_path_traversal:
                findings.append(
                    "- **[HIGH] Katman İhlali (`ARCH-001`)**: `UserController` doğrudan `SqlConnection`, raw SQL ve "
                    "`System.IO.File` erişimi yapıyor. Veri erişimi `IUserRepository`, rapor okuma `IReportStorage` servislerine taşınmalı."
                )
                findings.append(
                    "- **[HIGH] DIP & SRP İhlali (`ARCH-002`)**: Controller somut altyapı sınıflarına doğrudan bağımlı ve "
                    "hem kullanıcı arama hem rapor dışa aktarma sorumluluklarını üstleniyor."
                )
                findings.append(
                    "- **[MEDIUM] Anonim DTO & Hardcoded Path (`ARCH-003`, `ARCH-004`)**: Anonim nesne yerine `UserSummaryDto` "
                    "dönülmeli ve `\"/var/app/reports\"` yolu `IOptions<ReportStorageOptions>` üzerinden enjekte edilmeli."
                )
            if not findings:
                return "Mimari sınırlar ve SOLID prensipleri açısından ihlal tespit edilmedi."
            return "### Mimari Uygunluk Bulguları\n" + "\n".join(findings)

        if self.role == "test":
            findings = []
            if has_sql or has_path_traversal:
                findings.append(
                    "- **[HIGH] Eksik Birim ve Güvenlik Regresyon Testleri (`TEST-001`, `TEST-002`)**: "
                    "`SearchUsers` ve `ExportReport` için birim test bulunmuyor. SQL Injection (`' OR '1'='1`), "
                    "Path Traversal (`../../etc/passwd`) ve `PasswordHash` alanının yanıtta dönmediğini doğrulayan negatif testler eklenmeli."
                )
                findings.append(
                    "- **[MEDIUM] Test Edilebilirlik (`TEST-003`, `TEST-004`)**: Doğrudan `new SqlCommand` ve statik `File.ReadAllText` "
                    "çağrıları mock'lanabilirliği engelliyor; arayüz soyutlaması sonrası kaynak kapatma ve hata yolu testleri yazılmalı."
                )
            if not findings:
                return "Mevcut değişiklikler için ek test açığı tespit edilmedi."
            return "### Test ve Doğrulama Bulguları\n" + "\n".join(findings)

        if self.role == "lead":
            # Check if Path Traversal exists in diff but Security agent hasn't reported it yet
            has_path_finding = "path traversal & missing authorization" in lower
            if has_path_traversal and not has_path_finding and not is_reanalysis:
                decision = {
                    "approved": False,
                    "needs_reanalysis": True,
                    "reanalysis_agents": ["security"],
                    "reanalysis_feedback": {
                        "security": (
                            "Diff içindeki `ExportReport(string fileName)` metodunda `Path.Combine(\"/var/app/reports\", fileName)` "
                            "ve `File.ReadAllText(path)` kullanımı var. Lütfen `SEC-003` (Path Traversal) ve `SEC-005` "
                            "(Authorization) standartlarına göre tekrar analiz et."
                        )
                    },
                    "has_critical_findings": True,
                    "critical_summary": "Eksik kritik güvenlik bulgusu (Path Traversal) tespit edildi; tekrar analiz gerekiyor.",
                    "decision_reason": "Security Agent, ExportReport metodundaki Path Traversal (SEC-003) açığını atladı; tekrar analiz döngüsü başlatıldı.",
                    "audit_summary": "4 ajanın çıktısı denetlendi; Code Quality, Architecture ve Test raporları tutarlı ancak Security raporunda SEC-003 eksik.",
                    "final_pr_comment_markdown": "",
                }
                return json.dumps(decision, ensure_ascii=False, indent=2)

            has_critical = has_sql or has_secret or has_path_traversal
            pr_comment = (
                "## 🤖 AI Code Review (LangGraph Multi-Agent — Lead Onaylı)\n\n"
                + (
                    "### 🔒 Güvenlik Bulguları\n"
                    "- **[CRITICAL] `SEC-001` SQL Injection**: `SearchUsers` içinde string interpolation ile SQL oluşturuluyor; parametreli sorgu kullanın.\n"
                    "- **[CRITICAL] `SEC-002` Hardcoded Secret**: `AdminApiSecret` kaynak koddan kaldırılmalı ve loglanmamalı.\n"
                    "- **[CRITICAL] `SEC-003` / `SEC-005` Path Traversal & Auth**: `ExportReport` içinde `fileName` allowlist + canonical path kontrolü ve `[Authorize]` eklenmeli.\n"
                    "- **[CRITICAL] `SEC-004` Hassas Veri İfşası**: `PasswordHash` API yanıtından çıkarılmalı.\n\n"
                    "### 🧹 Kod Kalitesi\n"
                    "- **[HIGH] `QUAL-001` Async Regresyonu**: `ExecuteReaderAsync` ve `File.ReadAllTextAsync` kullanın.\n"
                    "- **[HIGH] `QUAL-002` Kaynak Yönetimi**: `SqlCommand` ve `SqlDataReader` için `using` bloğu ekleyin.\n"
                    "- **[MEDIUM] `QUAL-003` / `QUAL-004`**: `Console.WriteLine` yerine `ILogger` ve girdi guard clause'ları ekleyin.\n\n"
                    "### 🏗️ Mimari Uygunluk\n"
                    "- **[HIGH] `ARCH-001` / `ARCH-002`**: Controller içindeki SQL ve dosya erişimini `IUserRepository` ve `IReportStorage` katmanlarına ayırın.\n"
                    "- **[MEDIUM] `ARCH-003` / `ARCH-004`**: Tipli DTO dönün ve `/var/app/reports` yolunu konfigürasyondan alın.\n\n"
                    "### 🧪 Test ve Doğrulama\n"
                    "- **[HIGH] `TEST-001` / `TEST-002`**: `SearchUsers` ve `ExportReport` için unit testler ile SQLi/Path Traversal negatif güvenlik testleri ekleyin.\n"
                    "- **[MEDIUM] `TEST-003` / `TEST-004`**: Altyapı bağımlılıklarını arayüzle soyutlayarak mock'lanabilir testler yazın.\n\n"
                    "### ✅ Özet\n"
                    "PR içinde birden fazla `CRITICAL` güvenlik açığı ve mimari/kalite ihlali mevcuttur. "
                    "Kritik değişiklikler nedeniyle Human-in-the-Loop onayı gereklidir."
                    if has_critical
                    else "### ✅ Özet\nDeğişiklikler repository standartlarına uygundur; kritik bulgu tespit edilmedi."
                )
            )
            decision = {
                "approved": True,
                "needs_reanalysis": False,
                "reanalysis_agents": [],
                "reanalysis_feedback": {},
                "has_critical_findings": has_critical,
                "critical_summary": (
                    "SQL Injection (SEC-001), Hardcoded Secret (SEC-002), Path Traversal (SEC-003) ve PasswordHash ifşası (SEC-004) tespit edildi."
                    if has_critical
                    else ""
                ),
                "decision_reason": (
                    "Tüm uzman ajanların bulguları orijinal diff ve RAG standartlarıyla doğrulandı; kritik bulgular için insan onayı gerekiyor."
                    if has_critical
                    else "Tüm uzman ajanların bulguları doğrulandı ve onaylandı."
                ),
                "audit_summary": "Security, Code Quality, Architecture ve Test ajanlarının raporları denetlendi; yanlış pozitif yok, tüm kritik bulgular kapsandı.",
                "final_pr_comment_markdown": pr_comment,
            }
            return json.dumps(decision, ensure_ascii=False, indent=2)

        return "Analiz tamamlandı."


class LLMClientFactory:
    """Creates per-agent LangChain chat models (live OpenRouter/OpenAI or local mock)."""

    def __init__(self, settings: AppSettings) -> None:
        self.settings = settings

    def create_chat_model(self, agent_role: str) -> BaseChatModel:
        if self.settings.should_use_mock_llm():
            return MockCodeReviewChatModel(role=agent_role)

        api_key = self.settings.resolve_api_key()
        if not api_key:
            raise ValueError(
                "LLM_MODE=live seçildi ancak OPENROUTER_API_KEY veya OPENAI_API_KEY tanımlı değil."
            )

        base_url = self.settings.resolve_base_url()
        model_name = self.settings.model_for_agent(agent_role)
        default_headers: dict[str, str] = {}
        if "openrouter.ai" in base_url.lower():
            default_headers["HTTP-Referer"] = "https://github.com/langgraph-pr-reviewer"
            default_headers["X-Title"] = "LangGraphPRReviewer"

        http_client = httpx.Client(
            transport=OpenRouterFallbackTransport(base_url=base_url),
            timeout=self.settings.llm_timeout_seconds,
        )

        return ChatOpenAI(
            model=model_name,
            api_key=api_key,
            base_url=base_url,
            temperature=0.1,
            timeout=self.settings.llm_timeout_seconds,
            max_retries=1,
            default_headers=default_headers or None,
            http_client=http_client,
        )
