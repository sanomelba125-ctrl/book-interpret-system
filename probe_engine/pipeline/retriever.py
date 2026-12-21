# -*- coding: utf-8 -*-
"""ChromaDB 向量检索与多后端 Embedder（本地 N-gram 零依赖测试 / 在线 API / RTX 4050 FP16 串行）。"""
import hashlib
import re
import threading
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Optional

import chromadb
import httpx
import numpy as np
from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    OpenAI,
    RateLimitError,
)
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential

from core.config import BASE_DIR, ProbeSettings, get_settings
from core.schemas import ParagraphNode


def _is_transient_embed_error(exc: BaseException) -> bool:
    """仅对 429 / 5xx / 网络与超时错误重试，绝不对 400 / 401 等客户端错误重试。"""
    if isinstance(
        exc,
        (
            RateLimitError,
            APITimeoutError,
            APIConnectionError,
            TimeoutError,
            ConnectionError,
            httpx.TimeoutException,
            httpx.NetworkError,
        ),
    ):
        return True
    if isinstance(exc, APIStatusError):
        return exc.status_code == 429 or exc.status_code >= 500
    return False


class BaseEmbedder(ABC):
    name: str
    dim: int

    @abstractmethod
    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        raise NotImplementedError


class LocalNgramEmbedder(BaseEmbedder):
    """基于 NumPy 的确定性中英文 N-gram L2 归一化稠密向量器（零外网下载，用于离线回归与架构验证）。"""

    def __init__(self, dim: int = 384) -> None:
        self.name = f"local_hash_ngram_{dim}d"
        self.dim = dim

    def _featurize(self, text: str) -> list[str]:
        low = text.lower().strip()
        tokens = re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]", low)
        feats: list[str] = []
        # 词/字 unigram 与 bigram
        feats.extend(tokens)
        for i in range(len(tokens) - 1):
            feats.append(tokens[i] + "_" + tokens[i + 1])
        # 英文词内部 3-gram 提升词根匹配
        for tok in re.findall(r"[a-z0-9]{3,}", low):
            for i in range(len(tok) - 2):
                feats.append("g3:" + tok[i : i + 3])
        return feats or ["<empty>"]

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        mat = np.zeros((len(texts), self.dim), dtype=np.float32)
        for row_idx, txt in enumerate(texts):
            vec = mat[row_idx]
            for feat in self._featurize(txt):
                digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
                val = int.from_bytes(digest, "little")
                bucket = val % self.dim
                sign = 1.0 if ((val >> 63) & 1) == 0 else -1.0
                vec[bucket] += sign
            norm = float(np.linalg.norm(vec))
            if norm > 1e-12:
                vec /= norm
        return mat.tolist()


class OnlineAPIEmbedder(BaseEmbedder):
    """OpenAI 兼容在线 Embedding API（如 SiliconFlow / 智谱 / DashScope BAAI/bge-m3）。"""

    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str = "BAAI/bge-m3",
        batch_size: int = 32,
        client: Optional[Any] = None,
    ) -> None:
        if not client and (not api_key or "replace" in api_key.lower()):
            raise ValueError("未配置有效的 EMBEDDING_API_KEY，无法使用在线 Embedding API。")
        self.name = f"api:{model}"
        self.dim = 1024
        self.model = model
        self.batch_size = batch_size
        self._client = client or OpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=30.0,
            max_retries=0,
        )

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=8),
        retry=retry_if_exception(_is_transient_embed_error),
        reraise=True,
    )
    def _embed_batch(self, batch: list[str]) -> list[list[float]]:
        resp = self._client.embeddings.create(model=self.model, input=batch)
        ordered = sorted(resp.data, key=lambda d: d.index)
        return [list(d.embedding) for d in ordered]

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        all_vecs: list[list[float]] = []
        for i in range(0, len(texts), self.batch_size):
            vecs = self._embed_batch(texts[i : i + self.batch_size])
            if vecs:
                self.dim = len(vecs[0])
            all_vecs.extend(vecs)
        return all_vecs


class LocalRTX4050Embedder(BaseEmbedder):
    """
    本机 RTX 4050 6GB FP16 串行推理封装：推理完即卸载释放显存。
    注意：依赖 torch + sentence_transformers，未安装时给出国内镜像安装提示，不隐式触发数 GB 下载。
    """

    def __init__(self, model_name: str = "BAAI/bge-m3", device: str = "cuda") -> None:
        self.name = f"local_rtx4050:{model_name}"
        self.dim = 1024
        self.model_name = model_name
        self.device = device
        self.last_peak_vram_mb: float = 0.0

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        try:
            import torch
            from sentence_transformers import SentenceTransformer
        except ImportError as exc:
            raise RuntimeError(
                "尚未安装 torch / sentence-transformers，已按流量安全规范阻止隐式大包下载。"
                "如需在 RTX 4050 实测本地模型，请先配置代理或国内镜像源后手动安装，"
                "或将 EMBEDDING_PROVIDER 设为 api / local_hash。"
            ) from exc

        use_cuda = self.device == "cuda" and torch.cuda.is_available()
        target_dev = "cuda" if use_cuda else "cpu"
        if use_cuda:
            torch.cuda.reset_peak_memory_stats()

        model = SentenceTransformer(
            self.model_name,
            device=target_dev,
            model_kwargs={"torch_dtype": torch.float16} if use_cuda else {},
        )
        try:
            vecs = model.encode(
                texts,
                batch_size=16,
                normalize_embeddings=True,
                show_progress_bar=False,
            )
            if use_cuda:
                self.last_peak_vram_mb = round(
                    torch.cuda.max_memory_allocated() / (1024 * 1024), 2
                )
            arr = np.asarray(vecs, dtype=np.float32)
            self.dim = int(arr.shape[1]) if arr.ndim == 2 else self.dim
            return arr.tolist()
        finally:
            del model
            if use_cuda:
                torch.cuda.empty_cache()


def build_embedder(
    provider: str = "local_hash",
    settings: Optional[ProbeSettings] = None,
) -> BaseEmbedder:
    cfg = settings or get_settings()
    key = provider.lower().strip()
    if key in ("local_hash", "offline", "ngram"):
        return LocalNgramEmbedder()
    if key == "api":
        api_key = cfg.embedding_api_key or cfg.llm_api_key
        return OnlineAPIEmbedder(
            api_key=api_key,
            base_url=cfg.embedding_base_url,
            model=cfg.embedding_model,
        )
    if key == "local_rtx4050":
        return LocalRTX4050Embedder(model_name=cfg.embedding_model)
    raise ValueError(f"未知 embedding_provider: {provider}")


class BookVectorStore:
    """基于 ChromaDB PersistentClient 的段落向量库（线程安全、按 Embedder+维度命名空间隔离）。"""

    def __init__(
        self,
        persist_dir: Optional[str | Path] = None,
        collection_name: str = "book_paragraphs",
        embedder: Optional[BaseEmbedder] = None,
    ) -> None:
        self.persist_dir = Path(persist_dir) if persist_dir else (BASE_DIR / "data" / "chroma_db")
        self.persist_dir.mkdir(parents=True, exist_ok=True)
        self.embedder = embedder or LocalNgramEmbedder()
        self._lock = threading.Lock()
        slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", self.embedder.name).strip("_-")[:24] or "emb"
        dim = int(getattr(self.embedder, "dim", 0) or 0)
        base = re.sub(r"[^a-zA-Z0-9_-]+", "_", collection_name).strip("_-")[:28] or "book_paragraphs"
        namespaced = f"{base}_{slug}_{dim}".strip("_-")[:63].rstrip("_-")
        if len(namespaced) < 3:
            namespaced = f"{namespaced}_col"
        self.collection_name = namespaced
        self._client: Optional[Any] = chromadb.PersistentClient(path=str(self.persist_dir))
        self._collection: Optional[Any] = self._client.get_or_create_collection(
            name=self.collection_name,
            metadata={"hnsw:space": "cosine", "embedder": self.embedder.name, "dim": dim},
        )

    def count(self) -> int:
        with self._lock:
            if self._collection is None:
                return 0
            return int(self._collection.count())

    def close(self) -> None:
        """释放底层 ChromaDB 客户端引用。"""
        with self._lock:
            client = self._client
            self._collection = None
            self._client = None
        if client is not None:
            close_fn = getattr(client, "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception:
                    pass

    def index_paragraphs(
        self, paragraphs: list[ParagraphNode], batch_size: int = 100
    ) -> int:
        if not paragraphs:
            return 0
        total = 0
        with self._lock:
            if self._collection is None:
                raise RuntimeError("BookVectorStore is closed")
            for i in range(0, len(paragraphs), batch_size):
                batch = paragraphs[i : i + batch_size]
                ids = [f"{p.book_id}:{p.para_id}" for p in batch]
                docs = [p.text for p in batch]
                metas = [
                    {
                        "book_id": p.book_id,
                        "para_id": p.para_id,
                        "chapter_no": int(p.chapter_no),
                        "section_no": int(p.section_no),
                    }
                    for p in batch
                ]
                embeddings = self.embedder.embed_texts(docs)
                self._collection.upsert(
                    ids=ids,
                    documents=docs,
                    metadatas=metas,
                    embeddings=embeddings,
                )
                total += len(batch)
        return total

    def search(
        self,
        query: str,
        top_k: int = 5,
        book_id: Optional[str] = None,
        chapter_no: Optional[int] = None,
    ) -> list[dict[str, Any]]:
        with self._lock:
            if self._collection is None:
                return []
            total_docs = self._collection.count()
            if total_docs == 0:
                return []

            conditions: list[dict[str, Any]] = []
            if book_id is not None:
                conditions.append({"book_id": book_id})
            if chapter_no is not None:
                conditions.append({"chapter_no": int(chapter_no)})

            where_filter: Optional[dict[str, Any]] = None
            if len(conditions) == 1:
                where_filter = conditions[0]
            elif len(conditions) > 1:
                where_filter = {"$and": conditions}

            q_vec = self.embedder.embed_texts([query])[0]
            res = self._collection.query(
                query_embeddings=[q_vec],
                n_results=min(top_k, max(1, total_docs)),
                where=where_filter,
                include=["documents", "metadatas", "distances"],
            )

        ids = res.get("ids", [[]])[0]
        docs = res.get("documents", [[]])[0]
        metas = res.get("metadatas", [[]])[0]
        dists = res.get("distances", [[]])[0]

        hits: list[dict[str, Any]] = []
        for pid, doc, meta, dist in zip(ids, docs, metas, dists):
            clean_para_id = meta.get("para_id") or (
                pid.split(":", 1)[1] if ":" in pid else pid
            )
            hits.append(
                {
                    "para_id": clean_para_id,
                    "vector_id": pid,
                    "book_id": meta.get("book_id", ""),
                    "chapter_no": meta.get("chapter_no"),
                    "section_no": meta.get("section_no"),
                    "text": doc,
                    "distance": round(float(dist), 4),
                    "score": round(max(0.0, 1.0 - float(dist)), 4),
                }
            )
        return hits
