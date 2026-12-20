"""按城市攻略分节入库，合并向量召回与本地文本检索。"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import tempfile
import uuid
from collections import Counter
from dataclasses import dataclass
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
    r"行程|路线|预算|[冬夏春秋]季|跨年|元旦|春节|国庆|周末|有什么|好玩的?|有哪些|请问|想去|"
    r"怎么[去走坐]?|如何|需要|提前|实名|预约|预订|订票|购票|门票|附近|周边|市内|住哪[里儿]?|吃什么|好吃的?|"
    r"什么|哪里|在哪[里儿]?"
)
_GUIDE_TITLE = re.compile(r"([\u4e00-\u9fff]{2,8}?)市?(?:旅游|旅行|游玩|自由行)?攻略")
# 城市名后跟街道后缀时保留整个街名供精确搜索。“南京路线”中的“路线”是查询意图。
_NOT_STREET = r"(?![东南西北中]?(?:路(?!线|况|程)|街|大道|大街))"
_INTENTS = (
    re.compile(r"美食|小吃|吃什么|好吃|餐厅|餐馆|早餐|午餐|晚餐|夜宵|特色菜|火锅"),
    re.compile(r"交通|怎么[去走坐]|路线|地铁|公交|换乘|高铁|机场|自驾|打车|乘车|步行(?!街)"),
    re.compile(r"住宿|住哪|酒店|民宿|宾馆|客栈|订房"),
    re.compile(r"预约|订票|购票|实名|预订|门票|放票"),
    re.compile(r"景点|景区|游览|游玩|好玩|博物[院馆]|公园|名胜"),
)
_SUMMARY_LIMIT = 500


def _city_pattern(names: Iterable[str]) -> re.Pattern:
    alternatives = "|".join(re.escape(name) for name in sorted(names, key=len, reverse=True))
    return re.compile(f"(?:{alternatives}){_NOT_STREET}")


_KNOWN_CITY = _city_pattern(CITY_TO_AIRPORT_CODE)


class SearchText(str):
    """Keep the legacy text interface and carry an explicit match count."""
    def __new__(cls, text, hits):
        result = super().__new__(cls, text)
        result.hits = hits
        return result

    def __getnewargs__(self):
        return str(self), self.hits


def _guide_city(title: str) -> str:
    known = _KNOWN_CITY.search(title)
    if known:
        return known[0]
    match = _GUIDE_TITLE.fullmatch(title)
    return match[1] if match else ""


def _guide_sections(doc: Document) -> Iterable[Document]:
    """在分块前确定攻略归属；旧向量块也可从正文标题或文件名恢复归属。"""
    metadata = doc.metadata or {}
    source = str(metadata.get("source") or "知识库")
    boundary = r"(?m)^[ \t]*---[ \t]*\r?$|(?=^#[ \t]+|^##[ \t]+[^\n]+(?:旅游|旅行|游玩|自由行)攻略[ \t]*$)"
    for part in re.split(boundary, doc.page_content):
        section = part.strip()
        if section:
            heading = re.match(r"^#{1,6}[ \t]+(.+)", section)
            title = str(metadata.get("title") or "")
            city = str(metadata.get("city") or "").removesuffix("市")
            if heading and (not title or section.startswith("# ") or _GUIDE_TITLE.fullmatch(heading[1])):
                title = heading[1].strip()
                city = _guide_city(title) or city
            city = city or _guide_city(title) or _guide_city(Path(source).stem)
            if not city and (leading := _KNOWN_CITY.match(section)):
                city = leading[0]
            yield Document(
                page_content=section, metadata={**metadata, "source": source, "title": title, "city": city}
            )


def generate_doc_id(doc: Document, chunk_index: int = 0) -> str:
    """基于来源路径、分块索引与完整内容生成稳定 UUID，避免重复入库。"""
    source = str(doc.metadata.get("source", ""))
    raw = f"{source}::{chunk_index}::{doc.page_content}".encode("utf-8")
    digest = hashlib.sha256(raw).hexdigest()[:32]
    return str(uuid.UUID(digest))


def load_single_file(file_path: Path, display_source: Optional[str] = None) -> list[Document]:
    """加载单个文件，按攻略分节并保留原始来源。"""
    ext = file_path.suffix.lower()
    if ext in {".txt", ".md"}:
        docs = [Document(page_content=file_path.read_text(encoding="utf-8"), metadata={"source": str(file_path)})]
    elif ext == ".pdf":
        from langchain_community.document_loaders import PyPDFLoader

        docs = PyPDFLoader(str(file_path)).load()
    elif ext == ".csv":
        from langchain_community.document_loaders import CSVLoader

        docs = CSVLoader(str(file_path), encoding="utf-8").load()
    else:
        raise ValueError(f"不支持的文件格式: {ext}")

    if display_source:
        for doc in docs:
            doc.metadata["source"] = display_source
    return [section for doc in docs for section in _guide_sections(doc)]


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


@dataclass(frozen=True)
class _Query:
    cities: set[str]
    terms: tuple[re.Pattern, ...]
    intents: tuple[re.Pattern, ...]
    keywords: set[str]

    @classmethod
    def parse(cls, text: str, documents: list[Document]) -> _Query:
        names = {doc.metadata["city"] for doc in documents if doc.metadata.get("city")}
        names.update(term[:-1] for term in _QUERY_SEPARATOR.split(text) if term.endswith("市") and len(term) > 2)
        pattern = _KNOWN_CITY
        if not names.issubset(CITY_TO_AIRPORT_CODE):
            pattern = _city_pattern(names.union(CITY_TO_AIRPORT_CODE))
        cities = set(pattern.findall(text))
        remaining = re.sub(pattern.pattern + "市?", " ", text.casefold())
        terms = {term for term in _QUERY_SEPARATOR.split(remaining) if len(term) >= 2}
        intents = tuple(intent for intent in _INTENTS if intent.search(remaining))
        keywords = {word for intent in intents for word in intent.findall(remaining)}
        keywords.update(
            word for word in _QUERY_SEPARATOR.split(text.casefold()) if len(word) >= 2 and word not in cities
        )
        return cls(
            cities,
            tuple(re.compile(re.escape(term) + _NOT_STREET) for term in sorted(terms)),
            intents,
            keywords or cities,
        )

    def accepts(self, doc: Document) -> bool:
        city = doc.metadata["city"]
        if self.cities:
            if city and city not in self.cities:
                return False
            if not city and not _city_pattern(self.cities).search(doc.page_content):
                return False
        text = (doc.metadata["title"] + "\n" + doc.page_content).casefold()
        return all(term.search(text) for term in self.terms)

    def relevance(self, passage: str) -> tuple[int, int, int, int]:
        text = passage.casefold()
        terms = sum(bool(term.search(text)) for term in self.terms)
        matches = [set(intent.findall(text)) for intent in self.intents]
        exact = sum(word in text for word in self.keywords)
        return terms, sum(map(bool, matches)), exact, sum(len(words) for words in matches)


def _passages(body: str, query: _Query) -> Iterable[str]:
    """短篇概览保留原文；具体问题按小节、段落和长段中的命中位置选取上下文。"""
    if not query.terms and len(query.intents) != 1 and len(body) <= _SUMMARY_LIMIT:
        yield body
        return
    heading = ""
    for part in re.split(r"(?m)\n[ \t]*\n+|(?=^#{1,6}[ \t]+)", body):
        paragraph = part.strip()
        if not paragraph:
            continue
        if paragraph.startswith("#") and "\n" not in paragraph:
            heading = paragraph + "\n"
            continue
        paragraph = heading + paragraph
        heading = ""
        if len(paragraph) <= _SUMMARY_LIMIT:
            yield paragraph
            continue
        text = paragraph.casefold()
        patterns = query.terms + query.intents or (_city_pattern(query.cities),)
        found = False
        for pattern in patterns:
            offset = 0
            while match := pattern.search(text, offset):
                found = True
                start = max(0, match.start() - _SUMMARY_LIMIT // 4)
                yield paragraph[start:start + _SUMMARY_LIMIT].strip()
                offset = match.start() + _SUMMARY_LIMIT // 2
        if not found:
            yield paragraph[:_SUMMARY_LIMIT]


def _rank_results(text: str, documents: list[Document], limit: int) -> SearchText:
    """同分时稳定保留向量召回顺序，正文及标题的匹配优先于召回顺位。"""
    query = _Query.parse(text, documents)
    if not query.cities and not query.terms:
        return SearchText(f"知识库中未找到与「{text}」相关的攻略。", 0)
    ranked = []
    for doc in documents:
        if not query.accepts(doc):
            continue
        title = doc.metadata["title"]
        body = doc.page_content
        first, _, rest = body.partition("\n")
        if first.startswith("#") and first.lstrip("#").strip() == title:
            body = rest.strip()
        summary = max(
            _passages(body, query),
            key=lambda part: (query.relevance(title + "\n" + part), query.relevance(part)),
            default="",
        )
        if not summary:
            continue
        relevance = query.relevance(title + "\n" + summary)
        if not query.terms and len(query.intents) == 1 and not relevance[1]:
            continue
        score = (relevance, bool(doc.metadata["city"]), bool(title))
        ranked.append((score, doc, summary))

    lines = []
    seen = []
    for _, doc, summary in sorted(ranked, key=lambda item: item[0], reverse=True):
        key = re.sub(r"[\W_]+", "", summary.casefold())
        if not key or any(key in other or other in key for other in seen):
            continue
        seen.append(key)
        title = doc.metadata["title"]
        city = doc.metadata["city"]
        location = f" · 城市: {city}" if city and city not in title else ""
        heading = f"# {title}\n" if title else ""
        lines.append(f"[{len(lines) + 1}] 来源: {doc.metadata['source']}{location}\n{heading}{summary}")
        if len(lines) == limit:
            break
    if not lines:
        return SearchText(f"知识库中未找到与「{text}」相关的攻略。", 0)
    return SearchText("\n\n".join(lines), len(lines))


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
        self._local_cache: dict[Path, tuple[tuple[int, ...], list[Document]]] = {}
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

    def _ingest_chunks(self, split_docs: list[Document], *, force_recreate: bool = False) -> int:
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
            return self._ingest_chunks(self.text_splitter.split_documents(docs), force_recreate=force_recreate)

    def ingest_uploaded_files(self, files: Iterable[tuple[str, bytes]]) -> dict[str, int | str]:
        """上传分块在当前实例可本地检索，启用向量时也增量入库。"""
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
                split = self.text_splitter.split_documents(docs)
                chunks += self._ingest_chunks(split) if vector else len(split)
                self._uploaded_fallback_docs.extend(split)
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
                if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS
            )
            if self.docs_directory.exists()
            else []
        )
        return {
            "mode": "local_fallback",
            "total_chunks": len(self._uploaded_fallback_docs),
            "sources": sorted(set(local_files) | {name for name, _ in self._uploaded_files}),
        }

    def _local_documents(self, stopped: Event) -> list[Document]:
        """只重新解析发生变化的文件；用本次扫描结果替换快照，移除已删除的文件。"""
        with self._lock:
            documents = list(self._uploaded_fallback_docs)
            current = {}
            for path in sorted(self.docs_directory.rglob("*")):
                if stopped.is_set():
                    return []
                if path.suffix.lower() not in SUPPORTED_EXTENSIONS or not path.is_file():
                    continue
                try:
                    stat = path.stat()
                    stamp = (stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
                    cached = self._local_cache.get(path)
                    if not cached or cached[0] != stamp:
                        source = str(path.relative_to(self.docs_directory))
                        cached = (stamp, load_single_file(path, display_source=source))
                    current[path] = cached
                    documents.extend(cached[1])
                except Exception as exc:
                    logger.warning("加载本地攻略失败，已跳过 [%s]: %s", path, type(exc).__name__)
            self._local_cache = current
            return documents

    async def search(self, query: str, k: Optional[int] = None) -> SearchText:
        """异步合并向量与本地攻略候选，按相关性去重后返回前 k 条。"""
        top_k = self._settings.rag_search_k if k is None else k
        if not query.strip() or type(top_k) is not int or top_k < 1:
            raise ValueError("无效的知识库查询")
        stopped = Event()
        try:
            return await bounded(lambda: asyncio.to_thread(self._search_sync, query.strip(), top_k, stopped))
        finally:
            stopped.set()

    def _search_sync(self, query: str, top_k: int, stopped: Event) -> SearchText:
        documents = []
        try:
            with self._lock:
                if stopped.is_set():
                    return SearchText("", 0)
                store = self._vector_store if self._ensure_vector_store() else None
            if stopped.is_set():
                return SearchText("", 0)
            if store is not None:
                for doc in store.similarity_search(query, k=top_k):
                    if stopped.is_set():
                        return SearchText("", 0)
                    documents.extend(_guide_sections(doc))
        except Exception as exc:
            logger.warning("向量检索异常，降级为本地文本匹配: %s", type(exc).__name__)

        if stopped.is_set():
            return SearchText("", 0)
        documents.extend(self._local_documents(stopped))
        if stopped.is_set():
            return SearchText("", 0)
        return _rank_results(query, documents, top_k)
