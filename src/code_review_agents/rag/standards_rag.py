"""Repository Standards RAG using LangChain splitters and InMemoryVectorStore."""

from __future__ import annotations

import hashlib
import math
import re
from pathlib import Path
from typing import Iterable

from langchain_core.documents import Document
from langchain_core.embeddings import Embeddings
from langchain_text_splitters import RecursiveCharacterTextSplitter


class HashedBoWEmbeddings(Embeddings):
    """Lightweight deterministic local embeddings (character + word n-gram hashing).

    Implements LangChain's `Embeddings` interface so RAG works reliably offline
    and without requiring a separate embeddings API key.
    """

    def __init__(self, dimensions: int = 384) -> None:
        self.dimensions = dimensions

    def _embed_text(self, text: str) -> list[float]:
        vec = [0.0] * self.dimensions
        normalized = text.lower()
        tokens = re.findall(r"[a-z0-9_çğıöşü]+", normalized)

        # Combine unigrams, bigrams, and character trigrams for robust multilingual matching
        features: list[str] = list(tokens)
        for i in range(len(tokens) - 1):
            features.append(f"{tokens[i]}_{tokens[i + 1]}")
        for tok in tokens:
            if len(tok) >= 4:
                for i in range(len(tok) - 2):
                    features.append(f"c3:{tok[i : i + 3]}")

        for feat in features:
            digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
            idx = int.from_bytes(digest[:4], "little") % self.dimensions
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            vec[idx] += sign

        norm = math.sqrt(sum(v * v for v in vec))
        if norm > 0.0:
            vec = [v / norm for v in vec]
        return vec

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._embed_text(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._embed_text(text)


_ROLE_KEYWORDS: dict[str, str] = {
    "security": "security sql injection secret api key path traversal passwordhash auth",
    "code_quality": "code quality async await disposable using code smell dead code naming error handling",
    "architecture": "architecture layered clean solid dependency inversion repository dto configuration",
    "test": "test unit test coverage security regression mocking testability edge case",
}


class RepositoryStandardsRAG:
    """Indexes repository standards documents and retrieves role-relevant guidelines."""

    def __init__(
        self,
        standards_dir: str | Path,
        embeddings: Embeddings | None = None,
        chunk_size: int = 600,
        chunk_overlap: int = 80,
    ) -> None:
        self.standards_dir = Path(standards_dir)
        self.embeddings = embeddings or HashedBoWEmbeddings()
        self.splitter = RecursiveCharacterTextSplitter(
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
            separators=["\n## ", "\n### ", "\n\n", "\n", " "],
        )
        self._store: list[tuple[Document, list[float]]] = []
        self._indexed_chunks: int = 0
        self._load_and_index()

    @property
    def indexed_chunks(self) -> int:
        return self._indexed_chunks

    def _infer_category(self, path: Path) -> str:
        name = path.stem.lower()
        if "security" in name or "sec" in name:
            return "security"
        if "quality" in name or "style" in name or "qual" in name:
            return "code_quality"
        if "arch" in name or "design" in name or "adr" in name:
            return "architecture"
        if "test" in name or "qa" in name:
            return "test"
        return "general"

    def _iter_standard_files(self) -> Iterable[Path]:
        if not self.standards_dir.exists():
            return []
        return sorted(
            p
            for p in self.standards_dir.rglob("*")
            if p.is_file() and p.suffix.lower() in {".md", ".txt"}
        )

    def _load_and_index(self) -> None:
        raw_docs: list[Document] = []
        for file_path in self._iter_standard_files():
            text = file_path.read_text(encoding="utf-8").strip()
            if not text:
                continue
            category = self._infer_category(file_path)
            raw_docs.append(
                Document(
                    page_content=text,
                    metadata={
                        "source": file_path.name,
                        "path": str(file_path),
                        "category": category,
                    },
                )
            )

        if not raw_docs:
            return

        chunks = self.splitter.split_documents(raw_docs)
        vectors = self.embeddings.embed_documents([c.page_content for c in chunks])
        self._store = list(zip(chunks, vectors))
        self._indexed_chunks = len(chunks)

    @staticmethod
    def _cosine_similarity(a: list[float], b: list[float]) -> float:
        dot = sum(x * y for x, y in zip(a, b))
        norm_a = math.sqrt(sum(x * x for x in a))
        norm_b = math.sqrt(sum(y * y for y in b))
        if norm_a == 0.0 or norm_b == 0.0:
            return 0.0
        return dot / (norm_a * norm_b)

    def _similarity_search(
        self,
        query: str,
        k: int,
        allowed_categories: set[str] | None = None,
    ) -> list[Document]:
        q_vec = self.embeddings.embed_query(query)
        scored: list[tuple[float, Document]] = []
        for doc, vec in self._store:
            if allowed_categories is not None and doc.metadata.get("category") not in allowed_categories:
                continue
            scored.append((self._cosine_similarity(q_vec, vec), doc))
        scored.sort(key=lambda item: item[0], reverse=True)
        return [doc for _, doc in scored[:k]]

    def retrieve_for_agent(
        self,
        agent_category: str,
        diff_text: str,
        k: int = 4,
    ) -> list[Document]:
        """Retrieve the most relevant repository standards for a specialist agent."""
        if self._indexed_chunks == 0:
            return []

        role_hint = _ROLE_KEYWORDS.get(agent_category, agent_category)
        diff_excerpt = diff_text[:1500]
        query = f"{role_hint}\n{diff_excerpt}"

        category_docs = self._similarity_search(
            query,
            k=k,
            allowed_categories={agent_category, "general"},
        )

        if len(category_docs) < k:
            extra = self._similarity_search(query, k=k)
            seen = {d.page_content for d in category_docs}
            for doc in extra:
                if doc.page_content not in seen:
                    category_docs.append(doc)
                    seen.add(doc.page_content)
                if len(category_docs) >= k:
                    break

        return category_docs[:k]

    def format_standards_context(
        self,
        agent_category: str,
        diff_text: str,
        k: int = 4,
    ) -> tuple[str, list[str]]:
        """Return formatted Markdown context + list of cited standard rule IDs/sources."""
        docs = self.retrieve_for_agent(agent_category, diff_text, k=k)
        if not docs:
            return "Repository standart dokümanı bulunamadı; genel mühendislik en iyi pratiklerini uygula.", []

        blocks: list[str] = []
        cited: list[str] = []
        rule_pattern = re.compile(r"\b(?:SEC|QUAL|ARCH|ADR|TEST)-\d{3}\b")

        for idx, doc in enumerate(docs, start=1):
            source = doc.metadata.get("source", "standards")
            found_rules = rule_pattern.findall(doc.page_content)
            for rule in found_rules:
                if rule not in cited:
                    cited.append(rule)
            if not found_rules and source not in cited:
                cited.append(source)
            blocks.append(f"### Standart #{idx} ({source})\n{doc.page_content}")

        return "\n\n".join(blocks), cited
