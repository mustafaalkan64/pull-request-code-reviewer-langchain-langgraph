# LangGraph & LangChain Multi-Agent PR Code Reviewer

`github-pr-commenter-maf-project` referans alınarak **Python + LangChain + LangGraph** ile geliştirilmiş, **paralel multi-agent**, **RAG tabanlı repository standartları**, **Lead Reviewer tekrar analiz döngüsü**, **Human-in-the-Loop (`interrupt`)** ve **SQLite Checkpointing** destekli Pull Request Code Review workflow uygulaması.

## Mimari & Workflow Akışı

```mermaid
flowchart TD
    START([START]) --> D[dispatch_review]
    D -->|Parallel Fan-Out via Send| SEC[security_agent]
    D -->|Parallel Fan-Out via Send| QUAL[code_quality_agent]
    D -->|Parallel Fan-Out via Send| ARCH[architecture_agent]
    D -->|Parallel Fan-Out via Send| TEST[test_agent]

    SEC --> AGG[aggregate_reviews]
    QUAL --> AGG
    ARCH --> AGG
    TEST --> AGG

    AGG --> LEAD[lead_reviewer]

    LEAD -->|Eksik/Yanlış bulgu -> Tekrar Analiz| D
    LEAD -->|Onaylı + Kritik Bulgu -> HITL| HITL[human_approval\nLangGraph interrupt]
    LEAD -->|Onaylı + Kritik Değil| PR[post_pr_comment]
    LEAD -->|Reddedildi| REJ[handle_rejection]

    HITL -->|İnsan Onayı| PR
    HITL -->|İnsan Reddi| REJ

    PR --> EMAIL[send_email_notification]
    EMAIL --> END([END])
    REJ --> END
```

### Temel Özellikler

1. **4 Uzman Ajan Paralel (Concurrent) Çalışır**:
   - **Security Agent** (`security_agent`): SQL Injection, Path Traversal, Hardcoded Secrets, Sensitive Data Exposure, Auth/Authz.
   - **Code Quality Agent** (`code_quality_agent`): Code smell, dead code, naming, async/await regresyonları, resource leak, error handling.
   - **Architecture Agent** (`architecture_agent`): Layered/Clean Architecture sınırları, SOLID, DIP, DTO kontratları, konfigürasyon.
   - **Test Agent** (`test_agent`): Unit test eksikleri, güvenlik regresyon testleri, test edilebilirlik ve sınır durumları.
   - LangGraph `Send` API ile aynı superstep içinde eşzamanlı çalışır; `merge_reviews` reducer'ı ile paylaşılan `CodeReviewState` güvenli biçimde yönetilir.
2. **RAG ile Şirket & Repository Standartları**:
   - `standards/` altındaki dokümanlar LangChain `RecursiveCharacterTextSplitter` + `HashedBoWEmbeddings` ile indekslenir:
     - **Security Guidelines:** `standards/security_standards.md` (`SEC-*`)
     - **Coding Standards:** `standards/code_quality_standards.md` (`QUAL-*`)
     - **Architecture Standards & ADR:** `standards/architecture_standards.md` (`ARCH-*`) ve `standards/architecture_decisions_adr.md` (`ADR-*`)
     - **Testing Standards:** `standards/testing_standards.md` (`TEST-*`)
   - Her ajan kendi rolüne ve diff içeriğine en uygun standartları RAG üzerinden çekip bulgularında referans verir.
3. **Lead Reviewer & Tekrar Analiz Döngüsü**:
   - `lead_reviewer`, 4 uzman ajanın çıktılarını orijinal diff'e karşı denetler.
   - Yanlış veya eksik bulgu varsa (`needs_reanalysis=True`), `iteration < max_iterations` koşuluyla yalnızca ilgili ajanları geri bildirimle tekrar analiz döngüsüne sokar.
4. **Kritik Değişikliklerde Human-in-the-Loop (HITL)**:
   - `CRITICAL` bulgu tespit edildiğinde `human_approval` node'u LangGraph'ın yerel `interrupt()` mekanizmasıyla workflow'u duraklatır ve insan onayı ister.
5. **SQLite Checkpointing ile Kaldığı Yerden Devam**:
   - `SqliteSaver` (`.checkpoints/review_workflow.db`) sayesinde duraklatılmış bir workflow farklı bir süreçte `resume` komutuyla kaldığı node'dan devam edebilir.
6. **GitHub PR Yorumu & SMTP E-posta Bildirimi**:
   - Referans projedeki gibi `DryRun=true` varsayılanıyla güvenli çalışır; gerçek token/SMTP verildiğinde mevcut AI yorumunu işaretçi (`<!-- langgraph-code-review:ai-pr-review -->`) ile günceller ve bildirim gönderir.

## Kurulum

```bash
uv sync --python 3.12
cp .env.example .env
```

## Çalıştırma

### 1. API Key olmadan yerel demo (Mock LLM + Gerçek LangGraph, RAG, Loop, HITL, SQLite Checkpoint)

```bash
# İnteraktif çalıştırma (kritik bulguda sizden [e/h] onayı ister)
uv run pr-reviewer run --mock --diff-source Sample

# Duraklatıp checkpoint'ten devam etme testi
uv run pr-reviewer run --mock --diff-source Sample --thread-id demo-pr-1 --non-interactive
uv run pr-reviewer status --thread-id demo-pr-1
uv run pr-reviewer resume --thread-id demo-pr-1 --decision approve --notes "İncelendi, PR'a basılabilir"
```

### 2. Gerçek LLM ile çalıştırma (OpenRouter veya OpenAI)

```bash
OPENROUTER_API_KEY="sk-or-v1-..." uv run pr-reviewer run --diff-source Sample
```

### 3. LangGraph Mermaid Diyagramını Yazdırma

```bash
uv run pr-reviewer diagram
```

## REST API Olarak Ayağa Kaldırma ve Dışardan Çağırma

Uygulamayı FastAPI + Uvicorn REST API olarak başlatabilirsiniz:

```bash
uv run pr-reviewer serve --host 0.0.0.0 --port 8000
```

- **Swagger UI (İnteraktif Dokümantasyon):** `http://127.0.0.1:8000/docs`
- **Health Check:** `GET http://127.0.0.1:8000/health`

### Örnek `curl` Çağrıları

```bash
# 1. Sağlık kontrolü
curl http://127.0.0.1:8000/health

# 2. Yeni PR incelemesi başlatma (yerleşik Sample diff veya kendi git diff'inizle)
curl -X POST http://127.0.0.1:8000/api/v1/reviews \
  -H "Content-Type: application/json" \
  -d '{
    "diff_source": "Sample",
    "thread_id": "pr-101",
    "repository_owner": "acme",
    "repository_name": "demo-app",
    "pull_request_number": 101,
    "mock": true
  }'

# 3. Kendi git diff'inizi doğrudan JSON ile gönderme
curl -X POST http://127.0.0.1:8000/api/v1/reviews \
  -H "Content-Type: application/json" \
  -d '{
    "diff": "diff --git a/app.py b/app.py\n+++ b/app.py\n+def add(a, b):\n+    return a + b\n",
    "source_description": "Custom PR #5",
    "thread_id": "pr-5"
  }'

# 4. Checkpoint durumunu sorgulama
curl http://127.0.0.1:8000/api/v1/reviews/pr-101

# 5. Human-in-the-Loop (HITL) noktasında duraklayan incelemeyi onaylayıp devam ettirme
curl -X POST http://127.0.0.1:8000/api/v1/reviews/pr-101/resume \
  -H "Content-Type: application/json" \
  -d '{
    "approved": true,
    "reviewer": "Tech Lead",
    "notes": "Kritik bulgular doğrulandı, PR yorumu yayınlanabilir."
  }'
```

## Testler

```bash
uv run pytest -v
```

## Detaylı Kod Mimarisi ve Çalışma Rehberi

Baştan sona çağrı zinciri, ajanların oluşturulduğu yerler, LangGraph node/edge yapısı ve metot bazlı açıklamalar için bkz. [docs/ARCHITECTURE_AND_CODE_WALKTHROUGH.md](docs/ARCHITECTURE_AND_CODE_WALKTHROUGH.md).
