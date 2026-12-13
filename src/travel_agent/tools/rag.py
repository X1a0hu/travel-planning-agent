"""旅游攻略 RAG 检索模块。

改进点：
- 全项目统一使用 Settings.embedding_model，避免新旧向量维度不一致
- 使用 SHA-256 完整内容哈希生成稳定去重 ID
- 支持从本地目录构建、支持 Streamlit 上传文件增量入库
- 当向量库尚未构建或未配置 Embedding API Key 时，优雅回退为本地攻略文档片段匹配
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import tempfile
import uuid
from collections import Counter
from pathlib import Path
from threading import Event, RLock
from typing import Iterable, Optional

from langchain_core.documents import Document
from langchain_text_splitters import RecursiveCharacterTextSplitter

from travel_agent.config import Settings, build_embeddings, get_settings
from travel_agent.tools.airports import CITY_TO_AIRPORT_CODE
from travel_agent.tools.policy import bounded

logger = logging.getLogger(__name__)

SUPPORTED_EXTENSIONS = {".txt", ".md", ".pdf", ".csv"}
_QUERY_SEPARATOR = re.compile(
    r"[^\w]+|自由行|[一两二三四五六七八九十\d]+[日天]游|旅游|旅行|攻略|景点|美食|交通|住宿|酒店|推荐|游玩|"
    r"行程|路线|预算|[冬夏春秋]季|跨年|元旦|春节|国庆|周末|有什么|什么|好玩的?|有哪些|请问|想去"
)
_GUIDE_TITLE = re.compile(r"([\u4e00-\u9fff]{2,8}?)市?(?:旅游|旅行|游玩|自由行)?攻略")
# 城市名后跟街道后缀时保留整个街名供精确搜索。“南京路线”中的“路线”是查询意图。
_NOT_STREET = r"(?![东南西北中]?(?:路(?!线|况|程)|街|大道|大街))"


class SearchText(str):
    """Keep the legacy text interface and carry an explicit match count."""
    def __new__(cls, text, hits):
        result = super().__new__(cls, text)
        result.hits = hits
        return result

    def __getnewargs__(self):
        return str(self), self.hits


def _guide_sections(doc: Document) -> Iterable[Document]:
    """按攻略分节，让上传文件的后续分块也保有原来的标题。"""
    for part in re.split(r"(?m)^[ \t]*---[ \t]*\r?$|(?=^#[ \t]+)", doc.page_content):
        section = part.strip()
        if section:
            heading = re.search(r"(?m)^#{1,6}[ \t]+(.+)$", section)
            title = heading[1].strip() if heading else ""
            yield Document(page_content=section, metadata={**doc.metadata, "title": title})


def generate_doc_id(doc: Document, chunk_index: int = 0) -> str:
    """基于来源路径、分块索引与完整内容生成稳定 UUID，避免重复入库。"""
    source = str(doc.metadata.get("source", ""))
    raw = f"{source}::{chunk_index}::{doc.page_content}".encode("utf-8")
    digest = hashlib.sha256(raw).hexdigest()[:32]
    return str(uuid.UUID(digest))


def load_single_file(file_path: Path, display_source: Optional[str] = None) -> list[Document]:
    """根据扩展名加载单个攻略文件（TXT / MD / PDF / CSV）。"""
    from langchain_community.document_loaders import CSVLoader, PyPDFLoader, TextLoader

    ext = file_path.suffix.lower()
    if ext in {".txt", ".md"}:
        docs = TextLoader(str(file_path), encoding="utf-8").load()
    elif ext == ".pdf":
        docs = PyPDFLoader(str(file_path)).load()
    elif ext == ".csv":
        docs = CSVLoader(str(file_path), encoding="utf-8").load()
    else:
        raise ValueError(f"不支持的文件格式: {ext}")

    if display_source:
        for doc in docs:
            doc.metadata["source"] = display_source
    return docs


def load_documents_from_path(source_path: str | Path, *, strict: bool = False) -> list[Document]:
    """加载单个文件或目录下全部受支持的攻略文档。"""
    path = Path(source_path).resolve()
    if not path.exists():
        raise FileNotFoundError(f"文档路径不存在: {path}")

    if path.is_file():
        return load_single_file(path)

    docs: list[Document] = []
    for file_path in sorted(path.rglob("*")):
        if not file_path.is_file() or file_path.suffix.lower() not in SUPPORTED_EXTENSIONS:
            continue
        try:
            docs.extend(load_single_file(file_path))
        except Exception as exc:
            if strict:
                raise
            logger.warning("加载文档失败，已跳过 [%s]: %s", file_path, exc)
    return docs


class TravelRAG:
    """旅游攻略知识库与检索器（延迟初始化向量库，带本地文本兜底）。"""

    COLLECTION_NAME = "travel_knowledge"

    def __init__(
        self,
        persist_directory: Optional[str | Path] = None,
        docs_directory: Optional[str | Path] = None,
        settings: Optional[Settings] = None,
    ) -> None:
        self._settings = settings or get_settings()
        self.persist_directory = (
            Path(persist_directory) if persist_directory else self._settings.resolved_chroma_dir
        )
        self.docs_directory = (
            Path(docs_directory) if docs_directory else self._settings.resolved_docs_dir
        )
        self.text_splitter = RecursiveCharacterTextSplitter(
            chunk_size=self._settings.rag_chunk_size,
            chunk_overlap=self._settings.rag_chunk_overlap,
        )
        self._embeddings = None
        self._vector_store = None
        self._imported_ids: set[str] = set()
        self._uploaded_fallback_docs: list[Document] = []
        self._uploaded_files: set[tuple[str, bytes]] = set()
        self._lock = RLock()

    def _get_embeddings(self):
        if self._embeddings is None:
            self._embeddings = build_embeddings(self._settings)
        return self._embeddings

    def _ensure_vector_store(self) -> bool:
        """如果磁盘上已存在持久化 ChromaDB 且 Embedding 配置可用，则加载之。"""
        if self._vector_store is not None:
            return True
        if not self.persist_directory.exists() or not any(self.persist_directory.iterdir()):
            return False
        if not self._settings.has_embedding_model:
            return False

        from langchain_chroma import Chroma

        self._vector_store = Chroma(
            persist_directory=str(self.persist_directory),
            embedding_function=self._get_embeddings(),
            collection_name=self.COLLECTION_NAME,
        )
        try:
            existing = self._vector_store.get(include=[])
            self._imported_ids = set(existing.get("ids") or [])
        except Exception as exc:
            logger.warning("读取已有向量库 ID 失败: %s", exc)
        return True

    def _ingest_documents(self, documents: list[Document], *, force_recreate: bool = False) -> int:
        split_docs = self.text_splitter.split_documents(documents)
        if not split_docs:
            if force_recreate:
                raise ValueError("来源中没有可索引的文本，无法重建知识库。")
            return 0
        source_indices = Counter()
        doc_ids = []
        for doc in split_docs:
            source = doc.metadata.get("source", "")
            doc_ids.append(generate_doc_id(doc, source_indices[source]))
            source_indices[source] += 1

        self._ensure_vector_store()
        obsolete = self._imported_ids.difference(doc_ids) if force_recreate else set()

        # 过滤重复块
        new_docs: list[Document] = []
        new_ids: list[str] = []
        seen_in_batch: set[str] = set()
        for doc, doc_id in zip(split_docs, doc_ids):
            if (not force_recreate and doc_id in self._imported_ids) or doc_id in seen_in_batch:
                continue
            seen_in_batch.add(doc_id)
            new_docs.append(doc)
            new_ids.append(doc_id)

        if not new_docs:
            return 0

        from langchain_chroma import Chroma

        embeddings = self._get_embeddings()
        self.persist_directory.mkdir(parents=True, exist_ok=True)
        batch_size = max(1, self._settings.rag_batch_size)

        for start in range(0, len(new_docs), batch_size):
            batch_docs = new_docs[start : start + batch_size]
            batch_ids = new_ids[start : start + batch_size]
            if self._vector_store is None:
                self._vector_store = Chroma.from_documents(
                    documents=batch_docs,
                    embedding=embeddings,
                    persist_directory=str(self.persist_directory),
                    collection_name=self.COLLECTION_NAME,
                    ids=batch_ids,
                )
            else:
                self._vector_store.add_documents(documents=batch_docs, ids=batch_ids)
            self._imported_ids.update(batch_ids)

        if obsolete:
            self._vector_store.delete(ids=list(obsolete))
            self._imported_ids.difference_update(obsolete)
        return len(new_docs)

    def build_knowledge_base(
        self,
        source_path: Optional[str | Path] = None,
        *,
        force_recreate: bool = False,
    ) -> int:
        """从文件或目录构建/增量更新持久化向量库，返回新增分块数。"""
        target = Path(source_path) if source_path else self.docs_directory
        docs = load_documents_from_path(target, strict=force_recreate)
        with self._lock:
            return self._ingest_documents(docs, force_recreate=force_recreate)

    def ingest_uploaded_files(self, files: Iterable[tuple[str, bytes]]) -> dict[str, int | str]:
        """导入用户上传的文件字节流（增量合并入向量库，无 Key 时加入本地兜底缓存）。"""
        file_count = chunks = 0
        vector = self._settings.has_embedding_model
        with self._lock, tempfile.TemporaryDirectory() as tmp_dir:
            for filename, content in files:
                key = (filename, hashlib.sha256(content).digest())
                if key in self._uploaded_files or Path(filename).suffix.lower() not in SUPPORTED_EXTENSIONS:
                    continue
                tmp_path = Path(tmp_dir) / Path(filename).name
                tmp_path.write_bytes(content)
                docs = load_single_file(tmp_path, display_source=filename)
                if vector:
                    chunks += self._ingest_documents(docs)
                else:
                    sections = (section for doc in docs for section in _guide_sections(doc))
                    split = self.text_splitter.split_documents(sections)
                    self._uploaded_fallback_docs.extend(split)
                    chunks += len(split)
                self._uploaded_files.add(key)
                file_count += 1
        return {"files": file_count, "chunks": chunks, "mode": "vector" if vector else "local_fallback"}

    def get_stats(self) -> dict[str, object]:
        """返回知识库统计信息。"""
        with self._lock:
            return self._get_stats()

    def _get_stats(self) -> dict[str, object]:
        if self._ensure_vector_store() and self._vector_store is not None:
            try:
                data = self._vector_store.get(include=["metadatas"])
                metadatas = data.get("metadatas") or []
                sources = sorted({str((m or {}).get("source", "未知")) for m in metadatas})
                return {
                    "mode": "vector",
                    "total_chunks": len(data.get("ids") or []),
                    "sources": sources,
                }
            except Exception as exc:
                logger.warning("获取向量库统计失败: %s", exc)

        local_files = (
            sorted(
                str(p.name)
                for p in self.docs_directory.rglob("*")
                if p.is_file() and p.suffix.lower() in {".txt", ".md"}
            )
            if self.docs_directory.exists()
            else []
        )
        return {
            "mode": "local_fallback",
            "total_chunks": len(self._uploaded_fallback_docs),
            "sources": sorted(set(local_files) | {name for name, _ in self._uploaded_files}),
        }

    def _fallback_keyword_search(self, query: str, k: int) -> str:
        """向量库不可用时的轻量本地文本检索，确保示例攻略开箱可查。"""
        with self._lock:
            candidates: list[Document] = list(self._uploaded_fallback_docs)
        if self.docs_directory.exists():
            for path in sorted(self.docs_directory.rglob("*")):
                if path.is_file() and path.suffix.lower() in {".txt", ".md"}:
                    try:
                        text = path.read_text(encoding="utf-8")
                    except Exception:
                        continue
                    doc = Document(page_content=text, metadata={"source": path.name})
                    candidates.extend(_guide_sections(doc))

        if not candidates:
            return SearchText("本地知识库暂无可用攻略文档。", 0)

        terms = {term for term in _QUERY_SEPARATOR.split(query.casefold()) if len(term) >= 2}
        # 从现有城市表和本地标题识别目的地，新增城市攻略无需再登记地名。
        city_names = set(CITY_TO_AIRPORT_CODE)
        for doc in candidates:
            match = _GUIDE_TITLE.fullmatch(doc.metadata.get("title", ""))
            if match:
                city_names.add(match[1])
        city_names.update(term[:-1] for term in terms if term.endswith("市") and len(term) > 2)
        alternatives = "|".join(re.escape(city) for city in sorted(city_names, key=len, reverse=True))
        city_pattern = re.compile(f"(?:{alternatives}){_NOT_STREET}")
        target_cities = set(city_pattern.findall(query))
        terms.update(target_cities)
        # 对尚未收录的地名同样屏蔽路名后缀，例如“中山”“嘉兴”与“中山路”“嘉兴路”。
        term_patterns = [re.compile(re.escape(term) + _NOT_STREET) for term in terms]
        scored: list[tuple[int, Document]] = []
        for doc in candidates:
            title = doc.metadata.get("title", "").casefold()
            body = doc.page_content.casefold()
            if target_cities:
                title_cities = set(city_pattern.findall(title))
                subject_cities = title_cities or set(city_pattern.findall(body))
                if target_cities.isdisjoint(subject_cities):
                    continue
            score = 0
            for pattern in term_patterns:
                if pattern.search(title):
                    score += 5
                elif pattern.search(body):
                    score += 1
                elif not target_cities:
                    # 未识别出城市时保留全部具体条件，避免仅凭一道菜召回异地攻略。
                    score = 0
                    break
            if score > 0:
                scored.append((score, doc))

        if not scored:
            return SearchText(f"知识库中未找到与「{query}」相关的攻略。", 0)

        scored.sort(key=lambda item: item[0], reverse=True)
        lines = ["（说明：向量库尚未构建，以下为本地攻略文本匹配结果）"]
        for idx, (_, doc) in enumerate(scored[:k], 1):
            source = doc.metadata.get("source", "本地文档")
            lines.append(f"[{idx}] 来源: {source}\n{doc.page_content[:500]}")
        return SearchText("\n\n".join(lines), len(lines) - 1)

    async def search(self, query: str, k: Optional[int] = None) -> str:
        """异步检索攻略内容（优先向量检索，未建库时自动回退本地文本匹配）。"""
        top_k = self._settings.rag_search_k if k is None else k
        if not query.strip() or type(top_k) is not int or top_k < 1:
            raise ValueError("无效的知识库查询")
        stopped = Event()
        try:
            return await bounded(lambda: asyncio.to_thread(self._search_sync, query.strip(), top_k, stopped))
        finally:
            stopped.set()

    def _search_sync(self, query: str, top_k: int, stopped: Event) -> str:
        try:
            with self._lock:
                if stopped.is_set():
                    return SearchText("", 0)
                store = self._vector_store if self._ensure_vector_store() else None
            if stopped.is_set():
                return SearchText("", 0)
            if store is not None:
                docs = [doc for doc in store.similarity_search(query, k=top_k) if doc.page_content.strip()]
                if not docs:
                    return SearchText(f"知识库中未找到与「{query}」相关的攻略。", 0)
                formatted = []
                for idx, doc in enumerate(docs, 1):
                    source = doc.metadata.get("source", "知识库")
                    formatted.append(f"[{idx}] 来源: {source}\n{doc.page_content[:500]}")
                return SearchText("\n\n".join(formatted), len(formatted))
        except Exception as exc:
            logger.warning("向量检索异常，降级为本地文本匹配: %s", type(exc).__name__)

        if stopped.is_set():
            return SearchText("", 0)
        return self._fallback_keyword_search(query, top_k)
