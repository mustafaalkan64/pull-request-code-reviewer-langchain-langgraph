# Kod Mimarisi ve Baştan Sona Çalışma Rehberi

Bu doküman, projedeki her dosyanın, sınıfın ve metodun **neden oluşturulduğunu**, **nereden çağrıldığını** ve **LangChain + LangGraph** bileşenlerinin (paralel ajanlar, RAG, tekrar analiz döngüsü, Human-in-the-Loop, Checkpointing) birlikte nasıl çalıştığını baştan sona açıklar.

---

## 1. Proje Klasör Haritası

```text
langchain-langgraph-sample-project/
├── .env / .env.example                 # API key, GitHub, SMTP, RAG ve Checkpoint ayarları
├── pyproject.toml                      # Bağımlılıklar ve `pr-reviewer` CLI giriş noktası
├── standards/                          # RAG tarafından indekslenen repo standart dokümanları
│   ├── security_standards.md           # Security Guidelines (SEC-001 .. SEC-005)
│   ├── code_quality_standards.md       # Coding Standards (QUAL-001 .. QUAL-004)
│   ├── architecture_standards.md       # Architecture Standards (ARCH-001 .. ARCH-004)
│   ├── architecture_decisions_adr.md   # Architecture Decision Records (ADR-001 .. ADR-004)
│   └── testing_standards.md            # Testing Standards (TEST-001 .. TEST-004)
├── src/code_review_agents/
│   ├── config.py                       # AppSettings (.env okuyucu)
│   ├── models.py                       # Pydantic domain modelleri (Request, Review, Decision vb.)
│   ├── api.py                          # FastAPI REST API (dışardan HTTP çağrıları)
│   ├── cli.py                          # Terminal CLI (`run`, `resume`, `status`, `diagram`, `serve`)
│   ├── agents/
│   │   └── prompts.py                  # 4 uzman ajan + Lead Reviewer sistem prompt'ları
│   ├── rag/
│   │   └── standards_rag.py            # RepositoryStandardsRAG + HashedBoWEmbeddings
│   ├── services/
│   │   ├── llm_factory.py              # LLMClientFactory + OpenRouterFallbackTransport + Mock LLM
│   │   ├── git_diff.py                 # GitDiffProvider (GitHub PR / Local git / Sample)
│   │   ├── github_pr.py                # GitHubPrCommentService (PR yorumu oluştur/güncelle)
│   │   └── email_notifier.py           # SmtpEmailService (e-posta bildirimi)
│   └── workflow/
│       ├── state.py                    # CodeReviewState + merge_reviews reducer
│       └── graph.py                    # LangGraph StateGraph (tüm node'lar, edge'ler, HITL, SQLite)
└── tests/
    ├── test_workflow.py                # Workflow, RAG, Loop, HITL ve Checkpointing testleri
    └── test_api.py                     # FastAPI uçtan uca yaşam döngüsü testi
```

---

## 2. Baştan Sona Çağrı Zinciri (End-to-End Call Flow)

Dışardan bir `POST /api/v1/reviews` isteği geldiğinde çağrıların izlediği tam yol:

```mermaid
sequenceDiagram
    participant Client as Dış İstemci (Swagger / curl)
    participant API as api.py (start_review)
    participant Diff as GitDiffProvider
    participant Graph as graph.py (LangGraph)
    participant RAG as RepositoryStandardsRAG
    participant LLM as LLMClientFactory / OpenRouter
    participant DB as SQLite Checkpointer

    Client->>API: POST /api/v1/reviews
    API->>Diff: get_diff("GitHubPr")
    Diff-->>API: (diff_text, source_desc)
    API->>Graph: _build_graph() -> build_review_workflow()
    API->>Graph: graph.invoke(initial_state, thread_id)

    Graph->>Graph: dispatch_review (iteration=1)
    par Paralel Fan-Out (Send API)
        Graph->>RAG: security_agent -> format_standards_context("security")
        Graph->>LLM: security_agent -> chain.invoke()
    and
        Graph->>RAG: code_quality_agent -> format_standards_context("code_quality")
        Graph->>LLM: code_quality_agent -> chain.invoke()
    and
        Graph->>RAG: architecture_agent -> format_standards_context("architecture")
        Graph->>LLM: architecture_agent -> chain.invoke()
    and
        Graph->>RAG: test_agent -> format_standards_context("test")
        Graph->>LLM: test_agent -> chain.invoke()
    end

    Note over Graph: Fan-In: merge_reviews reducer tüm sonuçları birleştirir
    Graph->>Graph: aggregate_reviews
    Graph->>LLM: lead_reviewer -> lead_chain.invoke()

    alt Eksik/Yanlış bulgu varsa (needs_reanalysis=True)
        Graph->>Graph: route_after_lead -> dispatch_review (iteration=2)
    else Kritik bulgu varsa (has_critical_findings=True)
        Graph->>DB: human_approval -> interrupt() (durum SQLite'a kaydedilir)
        Graph-->>API: __interrupt__ payload döner
        API-->>Client: status = PAUSED_FOR_HUMAN_APPROVAL
    end

    Client->>API: POST /api/v1/reviews/{thread_id}/resume (approved=true)
    API->>DB: graph.get_state(thread_id)
    API->>Graph: graph.invoke(Command(resume=...))
    Graph->>Graph: post_pr_comment -> send_email_notification -> END
    API-->>Client: status = APPROVED_AND_PUBLISHED
```

---

## 3. Agent'lar Nerede ve Nasıl Oluşturuluyor?

Bu projede bir "Agent", **3 parçanın birleşiminden** oluşur:
1. **Rol ve Kurallar (System Prompt):** [prompts.py](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/agents/prompts.py)
   - `SECURITY_SYSTEM_PROMPT`
   - `CODE_QUALITY_SYSTEM_PROMPT`
   - `ARCHITECTURE_SYSTEM_PROMPT`
   - `TEST_SYSTEM_PROMPT`
   - `LEAD_REVIEWER_SYSTEM_PROMPT`
2. **LLM Modeli (Beyin):** [llm_factory.py](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/services/llm_factory.py#L296-L338)
   - `LLMClientFactory.create_chat_model(agent_role)` çağrılır.
   - Gerçek modda (`OPENROUTER_API_KEY` veya `OPENAI_API_KEY` varsa) `ChatOpenAI` döner ve içine `OpenRouterFallbackTransport` enjekte edilir (HTTP `429/5xx` gelirse ücretsiz yedek modellere otomatik geçer).
   - Mock modda (`--mock` veya key yoksa) aynı LangChain `BaseChatModel` arayüzünü uygulayan `MockCodeReviewChatModel` döner.
3. **LangChain Runnable Zinciri + LangGraph Node'u:** [graph.py](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/workflow/graph.py#L131-L332)
   - `build_review_workflow()` açılır açılmaz 4 uzman model (`specialist_models`) ve `lead_model` oluşturulur ([graph.py:L141-L144](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/workflow/graph.py#L141-L144)).
   - `_make_specialist_node(category)` ([graph.py:L180-L247](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/workflow/graph.py#L180-L247)) her uzman rol için bir **closure (fabrika fonksiyonu)** üretir:
     - `ChatPromptTemplate.from_messages([SystemMessage(content=system_prompt), ("human", ...)])` ile prompt şablonunu kurar.
     - `chain = prompt_template | model` ile LangChain LCEL zincirini oluşturur.
     - Çalıştığında önce `rag.format_standards_context(...)` ile repo standartlarını çeker, sonra `chain.invoke(...)` ile LLM'i çağırır ve sonucu `SpecialistReviewResult` olarak state'e yazar.
   - `lead_reviewer` ([graph.py:L286-L332](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/workflow/graph.py#L286-L332)) ise `lead_chain = lead_prompt | lead_model` zincirini çağırır ve JSON yanıtı `_parse_lead_decision()` ile `LeadReviewDecision` modeline dönüştürür.

---

## 4. LangGraph Workflow Nerede ve Nasıl Çalışıyor?

Workflow'un kalbi iki dosyadadır:

### A. Paylaşılan State ve Paralel Birleştirme (`state.py`)
- [CodeReviewState](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/workflow/state.py#L30-L46): Workflow boyunca tüm node'ların okuyup güncellediği ortak sözlük (TypedDict).
- [merge_reviews](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/workflow/state.py#L19-L27): **Neden var?** 4 uzman ajan aynı anda paralel çalışıp `reviews` alanına yazarken birbirinin çıktısını ezmesin diye `Annotated[dict[str, SpecialistReviewResult], merge_reviews]` reducer'ı kullanılır. Ayrıca 2. iterasyonda sadece `security` ajanı tekrar çalışırsa, diğer 3 ajanın sonuçlarını koruyup yalnızca `security` sonucunu günceller.
- `execution_log: Annotated[list[str], operator.add]`: Her node'un eklediği log satırları listenin sonuna otomatik eklenir.

### B. StateGraph, Node'lar ve Edge'ler (`graph.py`)
Tüm graf [build_review_workflow](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/workflow/graph.py#L131-L497) içinde kurulur ve `graph.compile(checkpointer=checkpointer)` ile derlenir:

| Node Adı | Metot Konumu | Ne İşe Yarar? |
| --- | --- | --- |
| `dispatch_review` | [graph.py:L146](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/workflow/graph.py#L146-L173) | `iteration` sayacını artırır. İlk turda 4 ajanı, tekrar analiz turunda ise yalnızca Lead'in seçtiği `reanalysis_agents` listesini hedef olarak belirler. |
| *(Conditional Fan-Out)* | [fan_out_specialists](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/workflow/graph.py#L175-L178) | LangGraph `Send(node_name, state)` listesi döndürerek seçilen uzman ajanları **aynı superstep içinde paralel** tetikler. |
| `security_agent`, `code_quality_agent`, `architecture_agent`, `test_agent` | [_make_specialist_node](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/workflow/graph.py#L180-L247) | Her biri kendi kategorisine göre RAG'dan standart çeker, LLM ile diff'i inceler ve `reviews` sözlüğüne yazar. |
| `aggregate_reviews` | [graph.py:L249](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/workflow/graph.py#L249-L268) | **Fan-in bariyeridir.** Paralel çalışan tüm ajanlar bitince çalışır ve raporları tek Markdown özetinde birleştirir. |
| `lead_reviewer` | [graph.py:L286](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/workflow/graph.py#L286-L332) | 4 raporu orijinal diff'e göre denetler; tekrar analiz gerekip gerekmediğine, kritik bulgu olup olmadığına ve onaya karar verir. |
| *(Conditional Router)* | [route_after_lead](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/workflow/graph.py#L334-L349) | Karara göre 4 yoldan birine yönlendirir: `dispatch_review` (tekrar analiz), `human_approval` (kritik bulgu -> HITL), `post_pr_comment` (direkt onay), `handle_rejection` (red). |
| `human_approval` | [graph.py:L351](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/workflow/graph.py#L351-L396) | LangGraph'ın yerel `interrupt(interrupt_payload)` çağrısıyla workflow'u **duraklatır** ve durumu SQLite'a kaydeder. `Command(resume=...)` geldiğinde kaldığı satırdan devam eder. |
| *(Conditional Router)* | [route_after_human](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/workflow/graph.py#L398-L404) | İnsan onayladıysa `post_pr_comment`, reddettiyse `handle_rejection` node'una gider. |
| `post_pr_comment` | [graph.py:L406](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/workflow/graph.py#L406-L425) | `GitHubPrCommentService.post_comment()` ile PR yorumunu yayınlar (veya `DRY-RUN` simüle eder). |
| `send_email_notification` | [graph.py:L427](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/workflow/graph.py#L427-L447) | `SmtpEmailService.send_review_email()` ile e-posta bildirimini gönderir ve `final_status = "APPROVED_AND_PUBLISHED"` yazar. |
| `handle_rejection` | [graph.py:L449](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/workflow/graph.py#L449-L464) | Lead veya İnsan reddi durumunda PR yorumu atmadan `REJECTED_BY_LEAD` / `REJECTED_BY_HUMAN` ile güvenle sonlandırır. |

### C. Checkpointing Nasıl Çalışıyor?
- [create_sqlite_checkpointer](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/workflow/graph.py#L63-L70): `.checkpoints/review_workflow.db` SQLite veritabanını açar ve LangGraph'ın `SqliteSaver` nesnesini döner.
- Her `graph.invoke(..., config={"configurable": {"thread_id": thread_id}})` çağrısında LangGraph her superstep sonunda state snapshot'ını bu veritabanına yazar.
- Sunucu kapansa bile aynı `thread_id` ile `graph.get_state(config)` veya `graph.invoke(Command(resume=...), config=config)` çağrıldığında workflow tam durduğu node'dan devam eder.

---

## 5. Dosya Dosya, Metot Metot Detaylı Rehber

### 5.1. Giriş Noktaları: `api.py` ve `cli.py`

#### [api.py](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/api.py) (HTTP / REST API)
- `StartReviewPayload` ([L25](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/api.py#L25)), `ResumeReviewPayload` ([L51](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/api.py#L51)), `ReviewResponse` ([L61](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/api.py#L61)): FastAPI istek/yanıt şemaları ve Swagger UI dokümantasyon modelleri.
- `_serialize_model()` ([L76](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/api.py#L76)) & `_build_review_response()` ([L86](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/api.py#L86)): LangGraph'ın ham state sözlüğünü (içinde `__interrupt__` varsa `PAUSED_FOR_HUMAN_APPROVAL` olarak işaretleyerek) JSON-uyumlu `ReviewResponse`'a çevirir.
- `create_app()` ([L112](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/api.py#L112)): FastAPI uygulamasını üretir (testlerde `settings_override` ile izole test etmek için fabrika fonksiyonu yapıldı).
  - `_get_settings()` ([L125](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/api.py#L125)): Her istekte güncel `.env` ayarlarını okur, varsa `mock` parametresini uygular.
  - `_build_graph()` ([L133](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/api.py#L133)): RAG, LLMFactory, GitHub, SMTP ve SQLite checkpointer'ı kurup `build_review_workflow()` çağırır.
  - `health()` (`GET /health`, [L150](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/api.py#L150)): Sunucu, LLM modu ve RAG chunk sayısını döner.
  - `get_diagram()` (`GET /api/v1/diagram`, [L163](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/api.py#L163)): Derlenmiş LangGraph Mermaid diyagramını döner.
  - `start_review()` (`POST /api/v1/reviews`, [L172](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/api.py#L172)): Diff'i alır (`GitDiffProvider` veya payload'daki `diff`), `graph.invoke()` ile yeni workflow başlatır.
  - `get_review_status()` (`GET /api/v1/reviews/{thread_id}`, [L228](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/api.py#L228)): `graph.get_state()` ile SQLite'daki güncel checkpoint durumunu okur.
  - `resume_review()` (`POST /api/v1/reviews/{thread_id}/resume`, [L248](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/api.py#L248)): HITL'de bekleyen checkpoint'i `Command(resume=...)` ile devam ettirir.

#### [cli.py](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/cli.py) (Komut Satırı Arayüzü)
- `main()` ([L383](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/cli.py#L383)) -> `build_parser()` ([L331](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/cli.py#L331)): `pr-reviewer` komutunun alt komutlarını (`run`, `resume`, `status`, `diagram`, `serve`) yönetir.
- `cmd_run()` ([L164](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/cli.py#L164)): Terminalden workflow başlatır; HITL interrupt gelirse `_handle_interrupt_interactive()` ([L104](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/cli.py#L104)) ile kullanıcıya `[e/h]` sorar veya `--non-interactive` ise duraklatıp çıkar.
- `cmd_resume()` ([L231](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/cli.py#L231)) & `cmd_status()` ([L266](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/cli.py#L266)): Terminalden checkpoint devam ettirme ve sorgulama.
- `cmd_serve()` ([L310](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/cli.py#L310)): `uvicorn.run("code_review_agents.api:app", ...)` ile REST API'yi ayağa kaldırır.

---

### 5.2. Konfigürasyon ve Modeller: `config.py` ve `models.py`

#### [config.py](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/config.py)
- `AppSettings` ([L12](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/config.py#L12)): `pydantic-settings` ile `.env` ve ortam değişkenlerini tip güvenli okur.
- `resolve_api_key()` ([L64](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/config.py#L64)) & `resolve_base_url()` ([L67](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/config.py#L67)): OpenRouter veya OpenAI anahtarına göre doğru endpoint'i seçer.
- `should_use_mock_llm()` ([L73](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/config.py#L73)): `LLM_MODE=auto` iken API key varsa `live`, yoksa `mock` döndürür.
- `model_for_agent(agent_key)` ([L92](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/config.py#L92)): Ajan bazlı model seçimi (**Model Tiering**, ör. Lead için daha güçlü model) sağlar.

#### [models.py](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/models.py)
- `CodeReviewRequest` ([L12](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/models.py#L12)): Workflow'a giren PR diff ve repo meta verileri.
- `SpecialistReviewResult` ([L20](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/models.py#L20)): Her uzman ajanın çıktısı (bulgular, RAG'dan alıntılanan standartlar, kritik bayrağı, iterasyon, süre).
- `LeadReviewDecision` ([L30](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/models.py#L30)): Lead Reviewer'ın yapısal kararı (`approved`, `needs_reanalysis`, `reanalysis_agents`, `reanalysis_feedback`, `has_critical_findings`, `final_pr_comment_markdown`).
- `HumanApprovalDecision` ([L42](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/models.py#L42)), `PrCommentResult` ([L48](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/models.py#L48)), `EmailNotificationResult` ([L54](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/models.py#L54)).

---

### 5.3. RAG Katmanı: `standards_rag.py`

#### [standards_rag.py](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/rag/standards_rag.py)
- `HashedBoWEmbeddings` ([L16](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/rag/standards_rag.py#L16)): LangChain `Embeddings` arayüzünü uygulayan harici API'ye bağımlı olmayan yerel vektörleyici (unigram + bigram + karakter 3-gram hashing).
- `RepositoryStandardsRAG` ([L66](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/rag/standards_rag.py#L66)):
  - `_load_and_index()` ([L112](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/rag/standards_rag.py#L112)): `standards/` altındaki `.md`/`.txt` dosyalarını okur, dosya adına göre kategori (`security`, `code_quality`, `architecture`, `test`) atar, `RecursiveCharacterTextSplitter` ile böler ve vektörleştirir.
  - `retrieve_for_agent(agent_category, diff_text, k=4)` ([L162](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/rag/standards_rag.py#L162)): Ajanın rolüne uygun anahtar kelimeler + diff içeriğiyle cosine similarity araması yapar.
  - `format_standards_context()` ([L194](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/rag/standards_rag.py#L194)): Uzman ajanların `_make_specialist_node()` içinde çağırdığı metottur; getirilen chunk'ları Markdown bloğuna çevirir ve içindeki standart kodlarını (`SEC-001`, `QUAL-001`, `ARCH-002`, `ADR-001`, `TEST-001` vb.) ayıklar.

---

## 6. LangGraph & LangChain RAG Gereksinim Haritası

| Yetkinlik | Framework | Uygulandığı Yer | Açıklama |
| --- | --- | --- | --- |
| **State Yönetimi** | LangGraph | [state.py](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/workflow/state.py) | `CodeReviewState` + paralel 4 ajan çıktısını birleştiren `merge_reviews` reducer'ı |
| **Checkpointing** | LangGraph | [graph.py:L63](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/workflow/graph.py#L63-L70) | `SqliteSaver` (`.checkpoints/review_workflow.db`) ile `thread_id` bazlı kalıcı durum saklama ve kaldığı yerden devam |
| **Conditional Routing** | LangGraph | [graph.py:L175](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/workflow/graph.py#L175-L178), [L334](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/workflow/graph.py#L334-L349), [L398](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/workflow/graph.py#L398-L404) | `Send` ile paralel fan-out, Lead kararına göre tekrar analiz döngüsü / HITL / yayın / red yönlendirmesi |
| **Human-in-the-Loop (HITL)** | LangGraph | [graph.py:L351](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/workflow/graph.py#L351-L396) | Kritik bulgularda `interrupt()` ile duraklatma, CLI veya REST API'den `Command(resume=...)` ile devam |
| **RAG (Coding Standards, ADR, Security, Test)** | LangChain | [standards_rag.py](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/rag/standards_rag.py), `standards/*.md` | `RecursiveCharacterTextSplitter` + `HashedBoWEmbeddings` ile şirket standartlarını rol bazlı çekme ve alıntılama |
| **OpenRouter `:free` Fallback** | LangChain / httpx | [llm_factory.py:L31](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/services/llm_factory.py#L31-L104) | 4 paralel çağrıda `429/5xx` gelirse jitter'lı bekleme ile ücretsiz yedek modellere geçiş |

---

### 5.4. Servis Katmanı: `services/`

#### [llm_factory.py](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/services/llm_factory.py)
- `OpenRouterFallbackTransport` ([L31](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/services/llm_factory.py#L31)): `httpx.HTTPTransport` alt sınıfı. 4 ajan aynı anda OpenRouter `:free` modeline istek attığında `429` gelirse jitter'lı bekleme ile sıradaki ücretsiz yedek modele otomatik geçer.
- `MockCodeReviewChatModel` ([L107](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/services/llm_factory.py#L107)): API key olmadan tüm LangGraph akışını (paralel çalışma, 1. iterasyonda eksik bulgu -> 2. iterasyon tekrar analiz, HITL interrupt) deterministik test etmek için oluşturulmuştur.
- `LLMClientFactory.create_chat_model(agent_role)` ([L302](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/services/llm_factory.py#L302)): `build_review_workflow()` tarafından 5 kez (`security`, `code_quality`, `architecture`, `test`, `lead`) çağrılır.

#### [git_diff.py](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/services/git_diff.py)
- `GitDiffProvider.get_diff()` ([L73](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/services/git_diff.py#L73)): `api.py` ve `cli.py` tarafından çağrılır. Moduna göre `_try_github_pr_diff()` ([L146](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/services/git_diff.py#L146)), `_try_local_git_diff()` ([L123](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/services/git_diff.py#L123)) veya `SAMPLE_DIFF` döner; çok büyük diff'leri `_truncate()` ([L203](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/services/git_diff.py#L203)) ile kırpar.

#### [github_pr.py](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/services/github_pr.py) & [email_notifier.py](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/services/email_notifier.py)
- `GitHubPrCommentService.post_comment()` ([L19](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/services/github_pr.py#L19)): `graph.py` içindeki `post_pr_comment` node'undan çağrılır. `<!-- langgraph-code-review:ai-pr-review -->` işaretçisi sayesinde aynı PR'da yeni yorum biriktirmek yerine mevcut AI yorumunu günceller.
- `SmtpEmailService.send_review_email()` ([L20](file:///Users/mustafa.alkan/Documents/Workspace/Projects/langchain-langgraph-sample-project/src/code_review_agents/services/email_notifier.py#L20)): `graph.py` içindeki `send_email_notification` node'undan çağrılır.
