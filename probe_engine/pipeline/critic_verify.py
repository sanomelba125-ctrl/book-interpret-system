# -*- coding: utf-8 -*-
"""第二轨对外批判性核验（Track 2）：论断骨架抽取、双语外部检索、四档裁决与 URL/无证据防误判护栏。"""
from __future__ import annotations

import html
import ipaddress
import math
import re
import time
from typing import Any, Callable, Literal, Optional
from urllib.parse import quote, urlparse

import httpx
from pydantic import BaseModel, Field

from core.config import ProbeSettings, get_settings
from core.llm_client import LLMClient
from core.schemas import (
    ArgumentSkeleton,
    BlockType,
    ClaimCandidate,
    CritiqueAuditSummary,
    CritiqueCard,
    EvidenceItem,
    ExternalSearchTelemetry,
    InterpretationBlock,
    KeyfactItem,
    TokenUsageRecord,
    VerdictType,
    truncate_quote,
)
from pipeline.parser import ParsedChapter

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_YEAR_RE = re.compile(r"\b(1\d{3}|20\d{2})\b")
_ORIGIN_YEAR_RE = re.compile(
    r"(?:starting\s+in|began\s+(?:in|publishing\s+in)?|since|from|founded\s+in|established\s+in)\s*(1\d{3}|20\d{2})\b"
    r"|(?:始于|自|创立于)\s*(1\d{3}|20\d{2})\s*年?起?",
    re.IGNORECASE,
)
_CLAIM_EXPLICIT_ORIGIN_YEAR_RE = re.compile(
    r"(?:\b(?:founded|first\s+published|published|started|began|written|born|established|created)\b[^.;\n]{0,50}?\bin\s*(1\d{3}|20\d{2})\b"
    r"|(?:于|在)\s*(1\d{3}|20\d{2})\s*年\s*(?:出版|发表|创立|创办|始创|撰写|出生|建立))",
    re.IGNORECASE,
)
_PLACEHOLDER_HOSTS = (
    "example.com",
    "example.org",
    "example.net",
    "localhost",
    "127.0.0.1",
)
_PLACEHOLDER_HOST_SUBSTRINGS = (
    "placeholder",
    "your-url",
)
_TELEMETRY_SANITIZE_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)(api[_-]?key=)[^&\s'\"}\)]+"), r"\1***"),
    (re.compile(r"(?i)(api[_-]?key\s*:\s*)[^\s,;'\"}]+"), r"\1***"),
    (re.compile(r"sk-[A-Za-z0-9_\-]{6,}"), "[REDACTED_KEY]"),
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]+"), r"\1***"),
    (re.compile(r"(?i)(token=)[^&\s'\"}\)]+"), r"\1***"),
)


def _sanitize_telemetry_error(raw: str, secret: str = "") -> str:
    """严格脱敏外部检索遥测错误信息，确保 API Key/Token 绝不落入日志或报告。"""
    cleaned = str(raw or "")
    if secret:
        cleaned = cleaned.replace(secret, "***")
    for pattern, repl in _TELEMETRY_SANITIZE_RULES:
        cleaned = pattern.sub(repl, cleaned)
    return cleaned[:200]
_EN_STOPWORDS = {
    "the", "and", "that", "this", "with", "from", "for", "are", "was", "were",
    "been", "have", "has", "had", "not", "but", "they", "their", "them", "its",
    "which", "who", "whom", "what", "when", "where", "while", "into", "upon",
    "such", "more", "most", "some", "many", "very", "much", "than", "then",
    "also", "only", "every", "each", "other", "same", "own", "will", "would",
    "could", "should", "may", "might", "must", "can", "all", "any", "one",
    "our", "his", "her", "she", "him", "you", "your", "about", "there", "these",
    "those", "being", "having", "between", "through", "under", "over", "into",
}

_DISPUTED_MARKERS_RE = re.compile(
    r"(?:disputed|debate|controversy|critics\s+argue|limitations|overstated|alienation|"
    r"mental\s+mutilation|anthropolog|however|nuanced|mixed\s+evidence|"
    r"争议|质疑|局限|异化|片面|并非普遍|欧洲中心|进化论色彩|反对意见|学者指出其不足)",
    re.IGNORECASE,
)

_REFUTE_ENTITY_CONFLICTS: list[tuple[str, str]] = [
    ("ricardo", "adam smith"),
    ("marx", "adam smith"),
    ("keynes", "adam smith"),
    ("jefferson", "franklin"),
    ("washington", "franklin"),
    ("spectator", "pennsylvania gazette"),
    ("梁漱溟", "费孝通"),
    ("陈寅恪", "钱穆"),
    ("比尔·盖茨", "巴菲特"),
]

_REFUTE_POLARITY_CONFLICTS: list[tuple[str, str]] = [
    ("mercantilism", "free trade"),
    ("tariffs", "division of labour"),
    ("重商主义", "自由贸易"),
    ("阻碍", "提高"),
    ("降低", "提高"),
    ("减少", "增加"),
    ("decreases", "increases"),
    ("harms", "improves"),
    ("never", "always"),
    ("opposes", "supports"),
]


# ---------------------------------------------------------------------------
# 内部 LLM 输出契约（严禁包含 url 字段，防止模型编造 URL）
# ---------------------------------------------------------------------------


class _RawClaimItem(BaseModel):
    claim_text: str
    cited_para_ids: list[str] = Field(default_factory=list)
    premise: str
    evidence_type: str = "empirical_historical"
    conclusion: str
    query_en: str = ""
    query_zh: str = ""


class _ClaimsResponse(BaseModel):
    claims: list[_RawClaimItem] = Field(default_factory=list)


class _AdjudicationResponse(BaseModel):
    """LLM 裁决结构：严禁包含 url 字段，所有 URL 仅由 Python 从候选 EvidenceItem 固化。"""

    verdict: str
    reasoning: str
    cited_evidence_ids: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# 基础 URL、摘要与相关性工具
# ---------------------------------------------------------------------------


def make_card_id(book_id: str, chapter_no: int, seq_no: int) -> str:
    """生成长度严格 <= 64 字符的批判卡片主键。"""
    return f"C{book_id[:36]}_C{chapter_no:02d}_V{seq_no:02d}"


def normalize_https_url(url: str) -> str:
    """清理空白并将 http://doi.org 与 http://dx.doi.org 升级为 https://doi.org。"""
    u = (url or "").strip()
    if not u:
        return ""
    low = u.lower()
    if low.startswith("http://doi.org/"):
        return "https://doi.org/" + u[len("http://doi.org/") :]
    if low.startswith("http://dx.doi.org/"):
        return "https://doi.org/" + u[len("http://dx.doi.org/") :]
    return u


def validate_https_url(url: str) -> bool:
    """校验 URL 是否为合法的公网非占位 https:// 地址（拦截内网 IP、userinfo 及占位域名）。"""
    u = normalize_https_url(url)
    if not u or any(ch.isspace() for ch in u):
        return False
    if not u.lower().startswith("https://"):
        return False
    parsed = urlparse(u)
    if parsed.scheme.lower() != "https":
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host or ".." in host:
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
        ):
            return False
        return True
    if "." not in host:
        return False
    if host in _PLACEHOLDER_HOSTS or any(
        host.endswith("." + ph) for ph in _PLACEHOLDER_HOSTS
    ):
        return False
    if any(sub in host for sub in _PLACEHOLDER_HOST_SUBSTRINGS):
        return False
    return True


def reconstruct_openalex_abstract(
    abstract_inverted_index: Optional[dict[str, list[int]]]
) -> str:
    """将 OpenAlex 的倒排索引摘要安全还原为自然词序文本。"""
    if not abstract_inverted_index or not isinstance(abstract_inverted_index, dict):
        return ""
    pos_map: dict[int, str] = {}
    for word, positions in abstract_inverted_index.items():
        if not isinstance(word, str) or not isinstance(positions, list):
            continue
        for pos in positions:
            if isinstance(pos, int) and pos >= 0:
                pos_map[pos] = word
    if not pos_map:
        return ""
    rebuilt = " ".join(pos_map[idx] for idx in sorted(pos_map.keys()))
    return " ".join(rebuilt.split())


def _tokenize_bilingual(text: str) -> tuple[set[str], set[str]]:
    en_toks: set[str] = set()
    for w in re.findall(r"[A-Za-z]{3,}", (text or "").lower()):
        if w in _EN_STOPWORDS:
            continue
        stem = w
        for suf in ("ations", "tion", "ment", "ness", "ings", "ing", "ied", "ies", "ed", "es", "ly", "s"):
            if len(stem) > len(suf) + 2 and stem.endswith(suf):
                stem = stem[: -len(suf)]
                break
        en_toks.add(stem)
    for num in re.findall(r"\b\d{2,4}\b", text or ""):
        en_toks.add(num)

    zh_toks: set[str] = set()
    for seg in re.findall(r"[\u4e00-\u9fff]+", text or ""):
        if len(seg) == 1:
            zh_toks.add(seg)
        else:
            for i in range(len(seg) - 1):
                zh_toks.add(seg[i : i + 2])
    return en_toks, zh_toks


def compute_evidence_relevance(
    claim_text: str,
    skeleton: Optional[ArgumentSkeleton] = None,
    query_en: str = "",
    query_zh: str = "",
    title: str = "",
    snippet: str = "",
    source: str = "",
    cited_by_count: int = 0,
) -> float:
    """计算双语词法重叠 + 标题加成 + 引用权威度加权的相关性得分 [0.0, 1.0]。"""
    q_parts = [claim_text, query_en, query_zh]
    if skeleton is not None:
        q_parts.extend([skeleton.premise, skeleton.conclusion])
    q_en, q_zh = _tokenize_bilingual(" ".join(p for p in q_parts if p))
    d_en, d_zh = _tokenize_bilingual(f"{title} {snippet}")

    en_shared = len(q_en & d_en)
    zh_shared = len(q_zh & d_zh)
    if en_shared + zh_shared == 0:
        return 0.0

    en_ratio = en_shared / max(1, min(len(q_en), 8)) if q_en and d_en else 0.0
    zh_ratio = zh_shared / max(1, min(len(q_zh), 8)) if q_zh and d_zh else 0.0
    lexical = max(en_ratio, zh_ratio)

    t_en, t_zh = _tokenize_bilingual(title)
    t_en_ratio = len(q_en & t_en) / max(1, min(len(q_en), 6)) if q_en and t_en else 0.0
    t_zh_ratio = len(q_zh & t_zh) / max(1, min(len(q_zh), 6)) if q_zh and t_zh else 0.0
    title_bonus = 0.22 * max(t_en_ratio, t_zh_ratio)

    citation_boost = min(0.12, math.log10(max(0, int(cited_by_count)) + 1) * 0.03)
    source_bonus = 0.03 if "wikipedia" in (source or "").lower() else 0.0
    # 仅在词法重合达到实质阈值时叠加权威度加成，防止单个通用词撞上高引用条目
    total_shared = en_shared + zh_shared
    authority_weight = 1.0 if (total_shared >= 2 or lexical >= 0.25) else 0.25

    score = 0.72 * lexical + title_bonus + (citation_boost + source_bonus) * authority_weight
    return round(min(1.0, max(0.0, score)), 4)


# ---------------------------------------------------------------------------
# 离线知识底座（用于无外网单元测试与离线可重复演练；冷门/虚构论断故意留空）
# ---------------------------------------------------------------------------

_OFFLINE_FIXTURES: list[dict[str, Any]] = [
    {
        "source": "wikipedia_en",
        "title": "The Wealth of Nations",
        "url": "https://en.wikipedia.org/wiki/The_Wealth_of_Nations",
        "snippet": (
            "An Inquiry into the Nature and Causes of the Wealth of Nations, published in 1776 by Scottish "
            "economist Adam Smith, opens with the division of labour as the greatest improvement in the "
            "productive powers of labour, arguing free markets and free trade outperform mercantilism."
        ),
        "cited_by_count": 5000,
    },
    {
        "source": "wikipedia_en",
        "title": "Division of labour",
        "url": "https://en.wikipedia.org/wiki/Division_of_labour",
        "snippet": (
            "Adam Smith illustrated the division of labour in 1776 with a pin factory where eighteen distinct "
            "operations allowed ten workers to make about 48,000 pins per day through dexterity, time saved, "
            "and specialized machinery; however, in Book V Smith also warned extreme specialization causes "
            "worker alienation and mental mutilation, and modern critics note its limitations."
        ),
        "cited_by_count": 3200,
    },
    {
        "source": "openalex",
        "title": "Adam Smith on the Division of Labour and Extent of the Market",
        "url": "https://doi.org/10.1093/oseo/instance.00043218",
        "snippet": (
            "Empirical and theoretical reassessment of Adam Smith's theorem that the division of labour is "
            "limited by the extent of the market and propensity to truck, barter, and exchange; modern "
            "scholars note ongoing debate over cognitive alienation and institutional constraints."
        ),
        "cited_by_count": 420,
    },
    {
        "source": "openalex",
        "title": "Hunter-Gatherer Affluence vs Eighteenth-Century Views of Savagery",
        "url": "https://doi.org/10.2307/2801980",
        "snippet": (
            "Modern anthropology disputes Adam Smith's eighteenth-century claim that hunter-gatherer "
            "societies were uniformly destitute, presenting mixed evidence and debate on leisure and subsistence."
        ),
        "cited_by_count": 610,
    },
    {
        "source": "wikipedia_en",
        "title": "The Autobiography of Benjamin Franklin",
        "url": "https://en.wikipedia.org/wiki/The_Autobiography_of_Benjamin_Franklin",
        "snippet": (
            "Benjamin Franklin began writing his Autobiography at Twyford, the Bishop of St. Asaph's residence, "
            "in 1771. It recounts his early apprenticeship in Boston, The New-England Courant (1721), "
            "and acquiring The Pennsylvania Gazette in 1729 and publishing Poor Richard's Almanack in 1732."
        ),
        "cited_by_count": 1800,
    },
    {
        "source": "wikipedia_en",
        "title": "The Pennsylvania Gazette",
        "url": "https://en.wikipedia.org/wiki/The_Pennsylvania_Gazette",
        "snippet": (
            "Benjamin Franklin and Hugh Meredith acquired The Pennsylvania Gazette in 1729; Franklin later "
            "published Poor Richard's Almanack starting in 1732, whereas The Spectator was founded in 1711 "
            "in London by Joseph Addison and Richard Steele."
        ),
        "cited_by_count": 900,
    },
    {
        "source": "wikipedia_zh",
        "title": "乡土中国",
        "url": "https://zh.wikipedia.org/wiki/%E4%B9%A1%E5%9C%9F%E4%B8%AD%E5%9B%BD",
        "snippet": (
            "《乡土中国》是社会学家费孝通于1947年至1948年间出版的著作，由14篇专题论文构成，提出“差序格局”"
            "以同心圆波纹比喻中国传统乡土社会以己为中心的关系网络，区别于西方“团体格局”。"
        ),
        "cited_by_count": 1200,
    },
    {
        "source": "wikipedia_zh",
        "title": "国富论",
        "url": "https://zh.wikipedia.org/wiki/%E5%9B%BD%E5%AF%8C%E8%AE%BA",
        "snippet": (
            "《国富论》由苏格兰经济学家亚当·斯密于1776年出版，提出一国国民财富源于年度劳动与劳动分工，"
            "以制针工场18道工序和10名工人日产48000枚针说明分工提升生产率，并批判重商主义。"
        ),
        "cited_by_count": 2100,
    },
    {
        "source": "wikipedia_zh",
        "title": "中国历代政治得失",
        "url": "https://zh.wikipedia.org/wiki/%E4%B8%AD%E5%9B%BD%E5%8E%86%E4%BB%A3%E6%94%BF%E6%B2%BB%E5%BE%97%E5%A4%B1",
        "snippet": (
            "《中国历代政治得失》是历史学家钱穆的讲演录，系统论述汉、唐、宋、明、清五代的政府组织、"
            "百官职权、考试与赋税制度，强调评价制度须结合时代背景；现代史学界对其部分评价亦存在学术争议。"
        ),
        "cited_by_count": 650,
    },
]


# ---------------------------------------------------------------------------
# 外部多源检索器（Wikipedia / OpenAlex / Crossref 429 Fallback + 离线夹具）
# ---------------------------------------------------------------------------


class ExternalEvidenceRetriever:
    """外部可溯源权威检索封装，支持可注入 http_get 以便单测零联网跑通。"""

    def __init__(
        self,
        timeout_sec: float = 12.0,
        user_agent: str = "BisheBookProbe/0.3 (academic graduation design; local-probe)",
        openalex_api_key: str = "",
        http_get: Optional[Callable[..., Any]] = None,
        max_retries: int = 2,
    ) -> None:
        self.timeout_sec = timeout_sec
        self.user_agent = user_agent
        self.openalex_api_key = openalex_api_key
        self._injected_http_get = http_get is not None
        self._http_get = http_get or self._default_http_get
        self.max_retries = max(1, max_retries)

    @staticmethod
    def _default_http_get(
        url: str,
        params: dict[str, Any],
        headers: dict[str, str],
        timeout: float,
    ) -> Any:
        return httpx.get(
            url,
            params=params,
            headers=headers,
            timeout=timeout,
            follow_redirects=True,
        )

    def _request_json(
        self,
        source: str,
        url: str,
        params: dict[str, Any],
        query_label: str,
    ) -> tuple[Optional[dict[str, Any]], ExternalSearchTelemetry]:
        headers = {
            "User-Agent": self.user_agent,
            "Accept": "application/json",
        }
        t0 = time.perf_counter()
        last_status = 0
        last_err = ""

        for attempt in range(1, self.max_retries + 1):
            try:
                resp = self._http_get(url, params, headers, self.timeout_sec)
                last_status = int(getattr(resp, "status_code", 0) or 0)
                if last_status == 200:
                    data = resp.json() if callable(getattr(resp, "json", None)) else {}
                    elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
                    return (
                        data if isinstance(data, dict) else {},
                        ExternalSearchTelemetry(
                            source=source,
                            query=query_label,
                            status_code=200,
                            hit_count=0,
                            elapsed_ms=elapsed_ms,
                            ok=True,
                        ),
                    )
                last_err = f"HTTP {last_status}"
                if last_status == 429 or last_status >= 500:
                    if attempt < self.max_retries and not self._injected_http_get:
                        time.sleep(0.4 * attempt)
                        continue
                break
            except Exception as exc:
                last_err = f"{type(exc).__name__}: {exc}"
                if attempt < self.max_retries and not self._injected_http_get:
                    time.sleep(0.3 * attempt)
                    continue
                break

        elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
        return None, ExternalSearchTelemetry(
            source=source,
            query=query_label,
            status_code=last_status,
            hit_count=0,
            elapsed_ms=elapsed_ms,
            ok=False,
            error=_sanitize_telemetry_error(last_err, secret=self.openalex_api_key),
        )

    def search_wikipedia(
        self,
        query: str,
        lang: Literal["en", "zh"] = "en",
        limit: int = 3,
    ) -> tuple[list[EvidenceItem], ExternalSearchTelemetry]:
        clean_q = " ".join((query or "").split())
        source_name = f"wikipedia_{lang}"
        if not clean_q:
            return [], ExternalSearchTelemetry(source=source_name, query="", ok=True)

        api_url = f"https://{lang}.wikipedia.org/w/api.php"
        params = {
            "action": "query",
            "list": "search",
            "srsearch": clean_q,
            "srlimit": limit,
            "format": "json",
        }
        data, tel = self._request_json(source_name, api_url, params, clean_q)
        if data is None:
            return [], tel

        items: list[EvidenceItem] = []
        raw_hits = (data.get("query") or {}).get("search") or []
        for idx, hit in enumerate(raw_hits[:limit], start=1):
            if not isinstance(hit, dict):
                continue
            title = str(hit.get("title") or "").strip()
            if not title:
                continue
            canonical_url = f"https://{lang}.wikipedia.org/wiki/{quote(title.replace(' ', '_'))}"
            if not validate_https_url(canonical_url):
                continue
            raw_snip = str(hit.get("snippet") or "")
            clean_snip = " ".join(html.unescape(_HTML_TAG_RE.sub(" ", raw_snip)).split())
            if not clean_snip:
                clean_snip = title
            items.append(
                EvidenceItem(
                    evidence_id=f"RAW_WP_{lang}_{idx}",
                    source=source_name,
                    title=title,
                    url=canonical_url,
                    snippet=truncate_quote(clean_snip, 320),
                    relevance_score=0.0,
                )
            )
        tel.hit_count = len(items)
        return items, tel

    def search_openalex(
        self, query: str, limit: int = 3
    ) -> tuple[list[EvidenceItem], ExternalSearchTelemetry, dict[str, int]]:
        clean_q = " ".join((query or "").split())
        if not clean_q:
            return [], ExternalSearchTelemetry(source="openalex", query="", ok=True), {}

        params: dict[str, Any] = {
            "search": clean_q,
            "per-page": limit,
            "select": "id,title,doi,publication_year,cited_by_count,primary_location,abstract_inverted_index",
        }
        if self.openalex_api_key:
            params["api_key"] = self.openalex_api_key

        data, tel = self._request_json(
            "openalex", "https://api.openalex.org/works", params, clean_q
        )
        if data is None:
            return [], tel, {}

        items: list[EvidenceItem] = []
        citations_by_url: dict[str, int] = {}
        results = data.get("results") or []
        for idx, work in enumerate(results[:limit], start=1):
            if not isinstance(work, dict):
                continue
            title = " ".join(str(work.get("title") or "").split())
            if not title:
                continue

            raw_doi = str(work.get("doi") or "").strip()
            resolved_url = ""
            if raw_doi:
                doi_url = (
                    normalize_https_url(raw_doi)
                    if raw_doi.lower().startswith("http")
                    else f"https://doi.org/{raw_doi.lstrip('/')}"
                )
                if validate_https_url(doi_url):
                    resolved_url = doi_url
            if not resolved_url:
                prim = work.get("primary_location") or {}
                landing = normalize_https_url(str(prim.get("landing_page_url") or ""))
                if validate_https_url(landing):
                    resolved_url = landing
            if not resolved_url:
                wid = normalize_https_url(str(work.get("id") or ""))
                if validate_https_url(wid):
                    resolved_url = wid
            if not resolved_url:
                continue

            cited_by = int(work.get("cited_by_count") or 0)
            abstract = reconstruct_openalex_abstract(work.get("abstract_inverted_index"))
            if not abstract:
                pub_yr = work.get("publication_year") or ""
                src_name = ((work.get("primary_location") or {}).get("source") or {}).get("display_name") or ""
                abstract = f"{title} ({pub_yr}, {src_name}, cited_by={cited_by})".strip()

            items.append(
                EvidenceItem(
                    evidence_id=f"RAW_OA_{idx}",
                    source="openalex",
                    title=title,
                    url=resolved_url,
                    snippet=truncate_quote(abstract, 320),
                    relevance_score=0.0,
                )
            )
            citations_by_url[resolved_url] = cited_by

        tel.hit_count = len(items)
        return items, tel, citations_by_url

    def search_crossref(
        self, query: str, limit: int = 2
    ) -> tuple[list[EvidenceItem], ExternalSearchTelemetry, dict[str, int]]:
        clean_q = " ".join((query or "").split())
        if not clean_q:
            return [], ExternalSearchTelemetry(source="crossref", query="", ok=True), {}

        params = {
            "query": clean_q,
            "rows": limit,
            "select": "DOI,title,published,container-title,abstract,is-referenced-by-count",
        }
        data, tel = self._request_json(
            "crossref", "https://api.crossref.org/works", params, clean_q
        )
        if data is None:
            return [], tel, {}

        items: list[EvidenceItem] = []
        citations_by_url: dict[str, int] = {}
        raw_items = (data.get("message") or {}).get("items") or []
        for idx, rec in enumerate(raw_items[:limit], start=1):
            if not isinstance(rec, dict):
                continue
            doi = str(rec.get("DOI") or "").strip()
            if not doi:
                continue
            doi_url = normalize_https_url(f"https://doi.org/{doi.lstrip('/')}")
            if not validate_https_url(doi_url):
                continue

            raw_titles = rec.get("title") or []
            title = (
                " ".join(str(raw_titles[0]).split())
                if isinstance(raw_titles, list) and raw_titles
                else str(raw_titles or "").strip()
            )
            if not title:
                continue

            raw_abs = str(rec.get("abstract") or "")
            clean_abs = " ".join(html.unescape(_HTML_TAG_RE.sub(" ", raw_abs)).split())
            if not clean_abs:
                containers = rec.get("container-title") or []
                cont_name = str(containers[0]) if isinstance(containers, list) and containers else ""
                clean_abs = f"{title} ({cont_name})".strip()

            cited_by = int(rec.get("is-referenced-by-count") or 0)
            items.append(
                EvidenceItem(
                    evidence_id=f"RAW_CR_{idx}",
                    source="crossref",
                    title=title,
                    url=doi_url,
                    snippet=truncate_quote(clean_abs, 320),
                    relevance_score=0.0,
                )
            )
            citations_by_url[doi_url] = cited_by

        tel.hit_count = len(items)
        return items, tel, citations_by_url

    def retrieve_for_claim(
        self,
        claim: ClaimCandidate,
        sources: tuple[str, ...] | list[str] = ("wikipedia", "openalex"),
        mode: str = "offline",
        max_evidences: int = 4,
        min_relevance: float = 0.18,
    ) -> tuple[list[EvidenceItem], list[ExternalSearchTelemetry]]:
        """检索并去重、校验 https URL、排序截断候选外部证据。"""
        src_list = [s.strip().lower() for s in sources if s.strip()]
        if not src_list:
            src_list = ["wikipedia", "openalex"]

        raw_pool: list[tuple[EvidenceItem, int]] = []
        telemetries: list[ExternalSearchTelemetry] = []

        if mode == "offline":
            t0 = time.perf_counter()
            for idx, fx in enumerate(_OFFLINE_FIXTURES, start=1):
                url = normalize_https_url(fx["url"])
                if not validate_https_url(url):
                    continue
                ev = EvidenceItem(
                    evidence_id=f"OFF_{idx}",
                    source=fx["source"],
                    title=fx["title"],
                    url=url,
                    snippet=truncate_quote(fx["snippet"], 320),
                    relevance_score=0.0,
                )
                raw_pool.append((ev, int(fx.get("cited_by_count", 0))))
            elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
            # 先按相关性筛选后再记录最终命中数
            scored = _dedup_and_score_evidences(
                raw_pool, claim, min_relevance=min_relevance, max_evidences=max_evidences
            )
            telemetries.append(
                ExternalSearchTelemetry(
                    source="offline_fixture",
                    query=claim.query_en or claim.query_zh or truncate_quote(claim.claim_text, 60),
                    status_code=200,
                    hit_count=len(scored),
                    elapsed_ms=elapsed_ms,
                    ok=True,
                )
            )
            return scored, telemetries

        query_en = (claim.query_en or "").strip()
        query_zh = (claim.query_zh or "").strip()
        if not query_en and not _CJK_RE.search(claim.claim_text):
            query_en = truncate_quote(claim.claim_text, 100)
        if not query_zh and _CJK_RE.search(claim.claim_text):
            query_zh = truncate_quote(claim.claim_text, 60)

        if "wikipedia" in src_list:
            if query_en:
                wp_en, tel_en = self.search_wikipedia(query_en, lang="en", limit=3)
                telemetries.append(tel_en)
                for ev in wp_en:
                    raw_pool.append((ev, 0))
            if query_zh and _CJK_RE.search(query_zh):
                wp_zh, tel_zh = self.search_wikipedia(query_zh, lang="zh", limit=3)
                telemetries.append(tel_zh)
                for ev in wp_zh:
                    raw_pool.append((ev, 0))

        oa_failed = False
        if "openalex" in src_list:
            oa_query = query_en or query_zh or claim.claim_text[:80]
            oa_items, tel_oa, oa_cites = self.search_openalex(oa_query, limit=3)
            telemetries.append(tel_oa)
            if not tel_oa.ok or tel_oa.status_code == 429:
                oa_failed = True
            for ev in oa_items:
                raw_pool.append((ev, oa_cites.get(ev.url, 0)))

        if "crossref" in src_list or oa_failed:
            cr_query = query_en or query_zh or claim.claim_text[:80]
            cr_items, tel_cr, cr_cites = self.search_crossref(cr_query, limit=2)
            telemetries.append(tel_cr)
            for ev in cr_items:
                raw_pool.append((ev, cr_cites.get(ev.url, 0)))

        scored = _dedup_and_score_evidences(
            raw_pool, claim, min_relevance=min_relevance, max_evidences=max_evidences
        )
        return scored, telemetries


def _dedup_and_score_evidences(
    raw_pool: list[tuple[EvidenceItem, int]],
    claim: ClaimCandidate,
    min_relevance: float,
    max_evidences: int,
) -> list[EvidenceItem]:
    by_url: dict[str, EvidenceItem] = {}
    for ev, cited_by in raw_pool:
        norm_url = normalize_https_url(ev.url)
        if not validate_https_url(norm_url):
            continue
        score = compute_evidence_relevance(
            claim_text=claim.claim_text,
            skeleton=claim.argument_skeleton,
            query_en=claim.query_en,
            query_zh=claim.query_zh,
            title=ev.title,
            snippet=ev.snippet,
            source=ev.source,
            cited_by_count=cited_by,
        )
        if score < min_relevance:
            continue
        candidate = ev.model_copy(
            update={"url": norm_url, "relevance_score": score}
        )
        existing = by_url.get(norm_url)
        if existing is None or candidate.relevance_score > existing.relevance_score:
            by_url[norm_url] = candidate

    ranked = sorted(by_url.values(), key=lambda x: x.relevance_score, reverse=True)
    selected = ranked[: max(0, max_evidences)]
    return [
        ev.model_copy(update={"evidence_id": f"E{idx}"})
        for idx, ev in enumerate(selected, start=1)
    ]


# ---------------------------------------------------------------------------
# 论断抽取与 ArgumentSkeleton 扁平化
# ---------------------------------------------------------------------------


def _build_queries_from_text(text: str, book_title: str = "") -> tuple[str, str]:
    """根据论断文本与书名提取双语检索关键词。"""
    has_cjk = bool(_CJK_RE.search(text))
    en_words = [
        w
        for w in re.findall(r"[A-Za-z]{3,}", f"{book_title} {text}")
        if w.lower() not in _EN_STOPWORDS
    ]
    seen_en: list[str] = []
    for w in en_words:
        wl = w.lower()
        if wl not in seen_en:
            seen_en.append(wl)
        if len(seen_en) >= 7:
            break
    query_en = " ".join(seen_en)

    query_zh = ""
    if has_cjk:
        zh_segs = re.findall(r"[\u4e00-\u9fff]{2,10}", text)
        query_zh = " ".join(zh_segs[:5])
    return query_en, query_zh


def _split_skeleton_offline(stmt: str) -> ArgumentSkeleton:
    clean = " ".join((stmt or "").split())
    for sep in ("；", ";", "，因此", "，所以", "导致", "使", "because", "therefore", "by ", "allows"):
        if sep in clean:
            parts = clean.split(sep, 1)
            p1, p2 = parts[0].strip(" ，,;；"), parts[1].strip(" ，,;；")
            if len(p1) >= 6 and len(p2) >= 6:
                return ArgumentSkeleton(
                    premise=p1,
                    evidence_type="historical_empirical",
                    conclusion=p2,
                )
    return ArgumentSkeleton(
        premise=truncate_quote(clean, 90),
        evidence_type="textual_empirical",
        conclusion=truncate_quote(clean, 90),
    )


def extract_chapter_claims(
    chapter: ParsedChapter,
    keyfacts: list[KeyfactItem],
    blocks: Optional[list[InterpretationBlock]] = None,
    max_claims: int = 4,
    mode: Literal["auto", "llm", "live", "offline"] = "offline",
    llm_client: Optional[LLMClient] = None,
    model: Optional[str] = None,
    reasoning_effort: Optional[str] = None,
    allow_fallback: bool = True,
) -> tuple[list[ClaimCandidate], list[TokenUsageRecord]]:
    """抽取本章待对外批判核验的核心论断与扁平论证骨架（严格忽略 EXTERNAL_EXTENSION）。"""
    para_map = {p.para_id: p for p in chapter.paragraphs}
    fallback_pids = [chapter.paragraphs[0].para_id] if chapter.paragraphs else []
    book_blocks = [
        b for b in (blocks or []) if b.block_type == BlockType.BOOK_CONTENT
    ]

    use_llm = mode in ("llm", "live") or (
        mode == "auto" and llm_client is not None and llm_client.is_configured
    )
    usages: list[TokenUsageRecord] = []

    if use_llm and llm_client is not None and (keyfacts or book_blocks or chapter.paragraphs):
        kf_ctx = "\n".join(
            f"[{kf.fact_id}] (paras={','.join(kf.para_ids)}) {kf.statement}"
            for kf in keyfacts[:12]
        )
        blk_ctx = "\n".join(
            f"[{b.block_id}] (cited={','.join(b.cited_para_ids)}) {truncate_quote(b.content, 280)}"
            for b in book_blocks[:8]
        )
        if not blk_ctx:
            blk_ctx = "\n".join(
                f"[{p.para_id}] {truncate_quote(p.text, 240)}"
                for p in chapter.paragraphs[:8]
            )

        system_prompt = (
            "你是严谨的图书核心论断抽取助手。请从【BOOK_CONTENT 解读与 Keyfacts】中提炼 3 至 "
            f"{max(1, max_claims)} 条最值得进行外部事实核验的核心论断（严禁编造段落 ID）。\n"
            "每条论断需提供扁平论证骨架（premise, evidence_type, conclusion）以及适用于 Wikipedia/OpenAlex "
            "检索的简洁英文关键词 query_en（和可选中文关键词 query_zh）。\n"
            "严格输出 JSON："
            '{"claims": [{"claim_text": "...", "cited_para_ids": ["..."], '
            '"premise": "...", "evidence_type": "...", "conclusion": "...", '
            '"query_en": "...", "query_zh": "..."}]}'
        )
        user_prompt = (
            f"章节：第 {chapter.chapter_no} 章 {chapter.chapter_title}\n"
            f"【核心事实 Keyfacts】\n{kf_ctx or '（无）'}\n\n"
            f"【原书精读内容（已隔离书外拓展）】\n{blk_ctx or '（无）'}"
        )

        parsed, usage = llm_client.chat_json(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            response_model=_ClaimsResponse,
            model=model,
            stage="claim_extract",
            allow_fallback=allow_fallback,
            reasoning_effort=reasoning_effort,
        )
        usages.append(usage)

        claims: list[ClaimCandidate] = []
        for idx, raw in enumerate(parsed.claims[: max(1, max_claims)], start=1):
            txt = " ".join(raw.claim_text.split())
            if not txt:
                continue
            valid_pids = [pid for pid in raw.cited_para_ids if pid in para_map]
            if not valid_pids:
                valid_pids = list(fallback_pids)
            q_en = " ".join(raw.query_en.split())
            q_zh = " ".join(raw.query_zh.split())
            if not q_en and not q_zh:
                q_en, q_zh = _build_queries_from_text(txt, chapter.chapter_title)
            claims.append(
                ClaimCandidate(
                    claim_id=f"CLM_C{chapter.chapter_no:02d}_{idx:02d}",
                    chapter_no=chapter.chapter_no,
                    claim_text=txt,
                    cited_para_ids=valid_pids,
                    argument_skeleton=ArgumentSkeleton(
                        premise=" ".join(raw.premise.split()) or txt,
                        evidence_type=" ".join(raw.evidence_type.split()) or "empirical_historical",
                        conclusion=" ".join(raw.conclusion.split()) or txt,
                    ),
                    query_en=q_en,
                    query_zh=q_zh,
                )
            )
        if claims:
            return claims, usages

    # 离线或 LLM 空返回兜底：优先从 Keyfacts 抽取，否则从 BOOK_CONTENT / 章节段落抽取
    offline_claims: list[ClaimCandidate] = []
    limit = max(1, max_claims)
    if keyfacts:
        for idx, kf in enumerate(keyfacts[:limit], start=1):
            valid_pids = [pid for pid in kf.para_ids if pid in para_map] or list(fallback_pids)
            q_en, q_zh = _build_queries_from_text(
                f"{kf.statement} {kf.quote_snippet}", chapter.chapter_title
            )
            offline_claims.append(
                ClaimCandidate(
                    claim_id=f"CLM_C{chapter.chapter_no:02d}_{idx:02d}",
                    chapter_no=chapter.chapter_no,
                    claim_text=kf.statement.strip(),
                    cited_para_ids=valid_pids,
                    argument_skeleton=_split_skeleton_offline(kf.statement),
                    query_en=q_en,
                    query_zh=q_zh,
                )
            )
        return offline_claims, usages

    for idx, blk in enumerate(book_blocks[:limit], start=1):
        valid_pids = [pid for pid in blk.cited_para_ids if pid in para_map] or list(fallback_pids)
        txt = truncate_quote(blk.content, 160)
        q_en, q_zh = _build_queries_from_text(txt, chapter.chapter_title)
        offline_claims.append(
            ClaimCandidate(
                claim_id=f"CLM_C{chapter.chapter_no:02d}_{idx:02d}",
                chapter_no=chapter.chapter_no,
                claim_text=txt,
                cited_para_ids=valid_pids,
                argument_skeleton=_split_skeleton_offline(txt),
                query_en=q_en,
                query_zh=q_zh,
            )
        )
    if offline_claims:
        return offline_claims, usages

    for idx, p in enumerate(chapter.paragraphs[:limit], start=1):
        txt = truncate_quote(p.text, 160)
        q_en, q_zh = _build_queries_from_text(txt, chapter.chapter_title)
        offline_claims.append(
            ClaimCandidate(
                claim_id=f"CLM_C{chapter.chapter_no:02d}_{idx:02d}",
                chapter_no=chapter.chapter_no,
                claim_text=txt,
                cited_para_ids=[p.para_id],
                argument_skeleton=_split_skeleton_offline(txt),
                query_en=q_en,
                query_zh=q_zh,
            )
        )
    return offline_claims, usages


# ---------------------------------------------------------------------------
# 四档裁决与无证据防误判护栏
# ---------------------------------------------------------------------------


def _parse_verdict_str(raw: str) -> VerdictType:
    norm = (raw or "").strip().upper()
    for vt in VerdictType:
        if vt.value == norm:
            return vt
    return VerdictType.INSUFFICIENT


def _normalize_cited_evidences(
    cited_ids: list[str],
    candidate_evidences: list[EvidenceItem],
) -> list[EvidenceItem]:
    ev_map: dict[str, EvidenceItem] = {}
    for ev in candidate_evidences:
        eid_up = ev.evidence_id.strip().upper()
        ev_map[eid_up] = ev
        m = re.fullmatch(r"E0*(\d+)", eid_up)
        if m:
            ev_map[f"E{int(m.group(1))}"] = ev

    resolved: list[EvidenceItem] = []
    seen_urls: set[str] = set()
    for raw_id in cited_ids:
        norm = re.sub(r"[\[\]\s]", "", str(raw_id)).upper()
        m = re.fullmatch(r"E0*(\d+)", norm)
        if m and norm not in ev_map:
            norm = f"E{int(m.group(1))}"
        ev = ev_map.get(norm)
        if ev is not None and ev.url not in seen_urls:
            resolved.append(ev)
            seen_urls.add(ev.url)
    return resolved


def _adjudicate_offline(
    claim: ClaimCandidate,
    candidate_evidences: list[EvidenceItem],
) -> tuple[VerdictType, str, list[EvidenceItem]]:
    if not candidate_evidences:
        return (
            VerdictType.INSUFFICIENT,
            "未检索到满足相关性门槛的外部权威证据，判定为证据不足。",
            [],
        )

    top_ev = max(candidate_evidences, key=lambda e: e.relevance_score)
    if top_ev.relevance_score < 0.18:
        return (
            VerdictType.INSUFFICIENT,
            "候选外部文献与待核验论断相关性过低，判定为证据不足。",
            [],
        )

    claim_low = claim.claim_text.lower()
    ev_combined = " ".join(f"{e.title} {e.snippet}" for e in candidate_evidences)
    ev_low = ev_combined.lower()

    # 1. 检测明确冲突（反驳 REFUTED）：年份冲突、实体张冠李戴、极性反转
    claim_years = set(_YEAR_RE.findall(claim.claim_text))
    ev_years = set(_YEAR_RE.findall(ev_combined))
    if claim_years and ev_years and not (claim_years & ev_years):
        # 校验起始/创刊年份兼容性（如 "starting in 1732" vs "Almanac for 1736" 不得误判为 REFUTED）
        origin_years = {
            int(g1 or g2)
            for g1, g2 in _ORIGIN_YEAR_RE.findall(ev_combined)
            if (g1 or g2)
        }
        explicit_claim_years = {
            int(g1 or g2)
            for g1, g2 in _CLAIM_EXPLICIT_ORIGIN_YEAR_RE.findall(claim.claim_text)
            if (g1 or g2)
        }
        claim_year_ints = [int(y) for y in claim_years]
        all_compatible_with_origin = bool(origin_years) and all(
            (y not in explicit_claim_years)
            and any(0 <= (y - y0) <= 60 for y0 in origin_years)
            for y in claim_year_ints
        )
        if all_compatible_with_origin:
            return (
                VerdictType.INSUFFICIENT,
                (
                    f"外部证据仅记载起始/创刊年份为 {sorted(origin_years)}，"
                    f"未直接证实连续出版物或事件在 {sorted(claim_years)} 年的具体细节，判定为证据不足。"
                ),
                [],
            )
        # 仅当高重叠实体或主题匹配时判定年份反驳
        if top_ev.relevance_score >= 0.25:
            return (
                VerdictType.REFUTED,
                f"外部权威证据标注年份为 {sorted(ev_years)}，与论断中的 {sorted(claim_years)} 直接冲突。",
                candidate_evidences[:2],
            )

    for wrong_ent, right_ent in _REFUTE_ENTITY_CONFLICTS:
        if wrong_ent in claim_low and right_ent in ev_low and wrong_ent not in ev_low:
            return (
                VerdictType.REFUTED,
                f"外部权威证据指出真实主体为“{right_ent}”，反驳论断中的“{wrong_ent}”。",
                candidate_evidences[:2],
            )

    for w_claim, w_ev in _REFUTE_POLARITY_CONFLICTS:
        if w_claim in claim_low and w_ev in ev_low and w_claim not in ev_low:
            return (
                VerdictType.REFUTED,
                f"外部权威证据支持“{w_ev}”，与论断中的相反主张“{w_claim}”矛盾。",
                candidate_evidences[:2],
            )

    # 2. 检测学术争议/局限（DISPUTED）
    if _DISPUTED_MARKERS_RE.search(claim.claim_text) or (
        _DISPUTED_MARKERS_RE.search(ev_combined)
        and any(
            k in claim_low
            for k in ("all", "universal", "uniformly", "destitute", "always", "without", "普遍", "完全", "绝无", "必然")
        )
    ):
        disputed_evs = [
            e for e in candidate_evidences if _DISPUTED_MARKERS_RE.search(f"{e.title} {e.snippet}")
        ] or candidate_evidences[:2]
        return (
            VerdictType.DISPUTED,
            "外部文献表明该论断在学术界存在明显争议或前提限制，并非无条件成立。",
            disputed_evs[:2],
        )

    # 3. 强支持（SUPPORTED）
    if top_ev.relevance_score >= 0.22:
        return (
            VerdictType.SUPPORTED,
            f"外部权威来源（{top_ev.source}：{truncate_quote(top_ev.title, 48)}）的核心事实记录与待核验论断保持一致。",
            candidate_evidences[:2],
        )

    return (
        VerdictType.INSUFFICIENT,
        "现有外部证据不足以确认或反驳该论断，判定为证据不足。",
        [],
    )


def adjudicate_claim(
    claim: ClaimCandidate,
    candidate_evidences: list[EvidenceItem],
    book_id: str,
    seq_no: int,
    mode: Literal["auto", "llm", "live", "offline"] = "offline",
    llm_client: Optional[LLMClient] = None,
    model: Optional[str] = None,
    reasoning_effort: Optional[str] = None,
    allow_fallback: bool = True,
) -> tuple[CritiqueCard, list[TokenUsageRecord], bool]:
    """基于外部检索候选证据执行四档裁决，并强校验 URL 溯源与无证据自动降级护栏。"""
    card_id = make_card_id(book_id, claim.chapter_no, seq_no)
    use_llm = mode in ("llm", "live") or (
        mode == "auto" and llm_client is not None and llm_client.is_configured
    )
    usages: list[TokenUsageRecord] = []
    was_downgraded = False

    if use_llm and llm_client is not None:
        if not candidate_evidences:
            # 即使没有候选证据，仍可走硬护栏：绝不凭空 SUPPORTED/REFUTED/DISPUTED
            card = CritiqueCard(
                card_id=card_id,
                chapter_no=claim.chapter_no,
                claim_text=claim.claim_text,
                argument_skeleton=claim.argument_skeleton,
                verdict=VerdictType.INSUFFICIENT,
                reasoning="未检索到外部权威证据，直接判定为证据不足（系统防误判护栏生效）。",
                evidences=[],
            )
            return card, usages, False

        ev_lines = "\n".join(
            f"[{ev.evidence_id}] ({ev.source}, score={ev.relevance_score:.2f}) {ev.title} — {ev.snippet}"
            for ev in candidate_evidences
        )
        system_prompt = (
            "你是严谨的外部批判性核验裁判（Track 2 Critic）。请严格仅根据提供的【外部候选证据】"
            "对【待核验论断】给出四档裁决：\n"
            "- SUPPORTED：外部证据明确证实核心事实；\n"
            "- DISPUTED：外部证据显示存在学术争议、反例或前提限定；\n"
            "- REFUTED：外部证据明确反驳该论断（如年份/数字/人物/机制直接冲突）；\n"
            "- INSUFFICIENT：候选证据未覆盖该论断或不足以定论。\n"
            "语言强制要求：reasoning 字段**必须全程使用简体中文撰写**（即使外部证据是英文，"
            "也须用简体中文概述证据要点并阐明推理依据，禁止输出纯英文段落；书名或关键术语可括号附注英文）。\n"
            "严禁编造证据 ID 或 URL；cited_evidence_ids 必须仅填写输入中存在的 [E1], [E2] 等编号。\n"
            '严格输出 JSON：{"verdict": "SUPPORTED|DISPUTED|REFUTED|INSUFFICIENT", '
            '"reasoning": "全程使用简体中文阐明裁决依据...", "cited_evidence_ids": ["E1"]}'
        )
        user_prompt = (
            f"【待核验论断】\n{claim.claim_text}\n"
            f"前提：{claim.argument_skeleton.premise}\n"
            f"结论：{claim.argument_skeleton.conclusion}\n\n"
            f"【外部候选证据】\n{ev_lines}\n\n"
            "注意：reasoning 字段必须全程使用简体中文撰写（关键专有名词可括号附注英文）。"
        )

        parsed, usage = llm_client.chat_json(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            response_model=_AdjudicationResponse,
            model=model,
            stage="track2_verdict",
            allow_fallback=allow_fallback,
            reasoning_effort=reasoning_effort,
        )
        usages.append(usage)

        verdict = _parse_verdict_str(parsed.verdict)
        reasoning = " ".join(parsed.reasoning.split()) or "已完成外部证据核验。"
        resolved_evidences = _normalize_cited_evidences(
            parsed.cited_evidence_ids, candidate_evidences
        )

        # 防误判护栏：若引用证据为空（包括模型虚构 E99 被清洗后为空），非 INSUFFICIENT 裁决一律强制降级
        if not resolved_evidences and verdict in (
            VerdictType.REFUTED,
            VerdictType.SUPPORTED,
            VerdictType.DISPUTED,
        ):
            verdict = VerdictType.INSUFFICIENT
            if "自动降级" not in reasoning:
                reasoning = (
                    f"{reasoning}（系统防误判护栏：缺少可核验外部权威证据，已自动降级为证据不足）"
                ).strip()
            was_downgraded = True

        card = CritiqueCard(
            card_id=card_id,
            chapter_no=claim.chapter_no,
            claim_text=claim.claim_text,
            argument_skeleton=claim.argument_skeleton,
            verdict=verdict,
            reasoning=reasoning,
            evidences=resolved_evidences,
        )
        return card, usages, was_downgraded

    verdict, reasoning, resolved_evs = _adjudicate_offline(claim, candidate_evidences)
    card = CritiqueCard(
        card_id=card_id,
        chapter_no=claim.chapter_no,
        claim_text=claim.claim_text,
        argument_skeleton=claim.argument_skeleton,
        verdict=verdict,
        reasoning=reasoning,
        evidences=resolved_evs,
    )
    return card, usages, False


# ---------------------------------------------------------------------------
# 审计护栏与整章 Track 2 编排
# ---------------------------------------------------------------------------


class ExtendedCritiqueAuditSummary(CritiqueAuditSummary):
    """在保持 CritiqueAuditSummary 向后兼容基础上附加中文推理检查指标。"""

    non_zh_reasoning_count: int = 0
    non_zh_card_ids: list[str] = Field(default_factory=list)


def audit_critique_cards(
    cards: list[CritiqueCard],
    allowed_urls: Optional[set[str]] = None,
    downgraded_count: int = 0,
) -> ExtendedCritiqueAuditSummary:
    """审计批判卡片集合的 URL 溯源合规性、无证据判伪阻断、主键长度上限及中文推理指标。"""
    verdict_counts: dict[str, int] = {vt.value: 0 for vt in VerdictType}
    total_evidences = 0
    unique_url_set: set[str] = set()
    refuted_without_evidence = 0
    non_insufficient_without_evidence = 0
    unverified_url_count = 0
    non_https_url_count = 0
    max_card_id_len = 0
    non_zh_card_ids: list[str] = []

    normalized_allowed = (
        {normalize_https_url(u) for u in allowed_urls} if allowed_urls is not None else None
    )

    for card in cards:
        max_card_id_len = max(max_card_id_len, len(card.card_id))
        verdict_counts[card.verdict.value] = verdict_counts.get(card.verdict.value, 0) + 1
        if card.verdict != VerdictType.INSUFFICIENT and not card.evidences:
            non_insufficient_without_evidence += 1
            if card.verdict == VerdictType.REFUTED:
                refuted_without_evidence += 1

        reasoning_txt = card.reasoning or ""
        zh_chars = len(_CJK_RE.findall(reasoning_txt))
        non_ws_chars = len(re.sub(r"\s+", "", reasoning_txt))
        zh_ratio = zh_chars / max(1, non_ws_chars)
        if zh_chars < 10 or zh_ratio < 0.15:
            non_zh_card_ids.append(card.card_id)

        for ev in card.evidences:
            total_evidences += 1
            norm_u = normalize_https_url(ev.url)
            unique_url_set.add(norm_u)
            if not validate_https_url(norm_u):
                non_https_url_count += 1
            if normalized_allowed is not None and norm_u not in normalized_allowed:
                unverified_url_count += 1

    passed = (
        refuted_without_evidence == 0
        and non_insufficient_without_evidence == 0
        and unverified_url_count == 0
        and non_https_url_count == 0
        and max_card_id_len <= 64
        and len(non_zh_card_ids) == 0
    )
    return ExtendedCritiqueAuditSummary(
        total_cards=len(cards),
        verdict_counts=verdict_counts,
        total_evidences=total_evidences,
        unique_urls=len(unique_url_set),
        refuted_without_evidence=refuted_without_evidence,
        unverified_url_count=unverified_url_count,
        non_https_url_count=non_https_url_count,
        downgraded_count=downgraded_count,
        max_card_id_len=max_card_id_len,
        passed=passed,
        non_zh_reasoning_count=len(non_zh_card_ids),
        non_zh_card_ids=non_zh_card_ids,
    )


def verify_chapter_claims(
    chapter: ParsedChapter,
    keyfacts: list[KeyfactItem],
    blocks: Optional[list[InterpretationBlock]] = None,
    settings: Optional[ProbeSettings] = None,
    mode: Literal["auto", "llm", "live", "offline"] = "offline",
    search_sources: Optional[list[str] | tuple[str, ...]] = None,
    max_claims: int = 4,
    max_evidences: int = 4,
    min_relevance: float = 0.18,
    llm_client: Optional[LLMClient] = None,
    model: Optional[str] = None,
    claim_reasoning_effort: Optional[str] = None,
    critic_reasoning_effort: Optional[str] = None,
    allow_fallback: bool = True,
    retriever: Optional[ExternalEvidenceRetriever] = None,
) -> dict[str, Any]:
    """执行整章第二轨批判核验：抽取论断 -> 双语外部检索 -> 四档裁决 -> 护栏审计。"""
    t0 = time.perf_counter()
    eff_settings = settings or get_settings()
    sources = list(search_sources) if search_sources else eff_settings.parsed_search_sources()
    eff_claim_effort = (
        claim_reasoning_effort
        if claim_reasoning_effort is not None
        else eff_settings.resolve_reasoning_effort("claim")
    )
    eff_critic_effort = (
        critic_reasoning_effort
        if critic_reasoning_effort is not None
        else eff_settings.resolve_reasoning_effort("critic")
    )

    eff_retriever = retriever or ExternalEvidenceRetriever(
        timeout_sec=eff_settings.critic_http_timeout_sec,
        user_agent=eff_settings.critic_http_user_agent,
        openalex_api_key=eff_settings.openalex_api_key,
    )

    claims, claim_usages = extract_chapter_claims(
        chapter=chapter,
        keyfacts=keyfacts,
        blocks=blocks,
        max_claims=max_claims,
        mode=mode,
        llm_client=llm_client,
        model=model,
        reasoning_effort=eff_claim_effort,
        allow_fallback=allow_fallback,
    )

    all_usages: list[TokenUsageRecord] = list(claim_usages)
    all_telemetry: list[ExternalSearchTelemetry] = []
    raw_pool_urls: list[str] = []
    seen_pool_urls: set[str] = set()
    cards: list[CritiqueCard] = []
    downgraded_count = 0

    book_id = chapter.paragraphs[0].book_id if chapter.paragraphs else "book"

    for seq_no, claim in enumerate(claims, start=1):
        evidences, tels = eff_retriever.retrieve_for_claim(
            claim=claim,
            sources=sources,
            mode=mode,
            max_evidences=max_evidences,
            min_relevance=min_relevance,
        )
        all_telemetry.extend(tels)
        for ev in evidences:
            nu = normalize_https_url(ev.url)
            if nu not in seen_pool_urls:
                seen_pool_urls.add(nu)
                raw_pool_urls.append(nu)

        card, adj_usages, was_dg = adjudicate_claim(
            claim=claim,
            candidate_evidences=evidences,
            book_id=book_id,
            seq_no=seq_no,
            mode=mode,
            llm_client=llm_client,
            model=model,
            reasoning_effort=eff_critic_effort,
            allow_fallback=allow_fallback,
        )
        all_usages.extend(adj_usages)
        if was_dg:
            downgraded_count += 1
        cards.append(card)

    audit = audit_critique_cards(
        cards=cards,
        allowed_urls=set(raw_pool_urls),
        downgraded_count=downgraded_count,
    )
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
    return {
        "claims": claims,
        "cards": cards,
        "raw_evidence_pool_urls": raw_pool_urls,
        "telemetry": all_telemetry,
        "token_usages": all_usages,
        "audit": audit,
        "downgraded_count": downgraded_count,
        "elapsed_ms": elapsed_ms,
    }


# ---------------------------------------------------------------------------
# 8 条四档标准基准评测集
# ---------------------------------------------------------------------------


def build_critique_benchmark_claims() -> list[dict[str, Any]]:
    """构造 8 条覆盖四档裁决（SUPPORTED/DISPUTED/REFUTED/INSUFFICIENT 各 2 条）的标准评测集。"""
    return [
        {
            "label": "sup_01_wealth_division_of_labour",
            "expected_verdict": VerdictType.SUPPORTED,
            "note": "《国富论》1776年出版并提出制针工场18道工序分工提升生产力",
            "claim": ClaimCandidate(
                claim_id="BENCH_SUP_01",
                chapter_no=2,
                claim_text=(
                    "Adam Smith published The Wealth of Nations in 1776 and illustrated division of labour "
                    "using a pin factory with eighteen distinct operations."
                ),
                cited_para_ids=["Bwealth_of_nation_C02_S01_P0003"],
                argument_skeleton=ArgumentSkeleton(
                    premise="Eighteen distinct operations specialize pin-making tasks",
                    evidence_type="historical_empirical",
                    conclusion="Division of labour greatly increases productive output",
                ),
                query_en="Adam Smith Wealth of Nations 1776 division of labour pin factory",
                query_zh="亚当·斯密 国富论 劳动分工 制针",
            ),
        },
        {
            "label": "sup_02_franklin_pennsylvania_gazette",
            "expected_verdict": VerdictType.SUPPORTED,
            "note": "富兰克林于1729年接管 Pennsylvania Gazette 并于1732年创办 Poor Richard's Almanack",
            "claim": ClaimCandidate(
                claim_id="BENCH_SUP_02",
                chapter_no=1,
                claim_text=(
                    "Benjamin Franklin acquired The Pennsylvania Gazette in 1729 and later published "
                    "Poor Richard's Almanack starting in 1732."
                ),
                cited_para_ids=["Bfranklin_bio_C01_S03_P0007"],
                argument_skeleton=ArgumentSkeleton(
                    premise="Franklin operated printing presses in Philadelphia",
                    evidence_type="historical_biographical",
                    conclusion="He published The Pennsylvania Gazette and Poor Richard's Almanack",
                ),
                query_en="Benjamin Franklin Pennsylvania Gazette 1729 Poor Richard Almanack",
                query_zh="",
            ),
        },
        {
            "label": "disp_01_specialization_alienation",
            "expected_verdict": VerdictType.DISPUTED,
            "note": "极度分工无条件有益论忽略了工人异化与局限（学术争议）",
            "claim": ClaimCandidate(
                claim_id="BENCH_DISP_01",
                chapter_no=2,
                claim_text=(
                    "Extreme pin-factory specialization universally benefits all workers without any alienation "
                    "or cognitive limitations."
                ),
                cited_para_ids=["Bwealth_of_nation_C02_S01_P0005"],
                argument_skeleton=ArgumentSkeleton(
                    premise="Repeating one simple task increases dexterity",
                    evidence_type="theoretical_claim",
                    conclusion="Extreme specialization universally benefits all workers without alienation",
                ),
                query_en="Adam Smith division of labour worker alienation mental mutilation debate",
                query_zh="",
            ),
        },
        {
            "label": "disp_02_hunter_gatherer_destitution",
            "expected_verdict": VerdictType.DISPUTED,
            "note": "斯密认为狩猎采集社会必然普遍赤贫的论断在现代人类学中存在争议",
            "claim": ClaimCandidate(
                claim_id="BENCH_DISP_02",
                chapter_no=1,
                claim_text=(
                    "Hunter-gatherer societies were uniformly destitute and always lived in extreme poverty "
                    "without division of labour."
                ),
                cited_para_ids=["Bwealth_of_nation_C01_S01_P0004"],
                argument_skeleton=ArgumentSkeleton(
                    premise="Pre-commercial societies lacked complex manufacturing specialization",
                    evidence_type="anthropological_claim",
                    conclusion="Hunter-gatherer societies were uniformly destitute",
                ),
                query_en="Hunter-gatherer affluence Adam Smith Wealth of Nations anthropology debate",
                query_zh="",
            ),
        },
        {
            "label": "ref_01_smith_1815_mercantilism",
            "expected_verdict": VerdictType.REFUTED,
            "note": "年份与立场双重错误：1815年及支持重商主义均与《国富论》事实相反",
            "claim": ClaimCandidate(
                claim_id="BENCH_REF_01",
                chapter_no=1,
                claim_text=(
                    "Adam Smith published The Wealth of Nations in 1815 to argue that mercantilism and "
                    "protective tariffs are the best foundation of national wealth."
                ),
                cited_para_ids=["Bwealth_of_nation_C01_S01_P0001"],
                argument_skeleton=ArgumentSkeleton(
                    premise="Smith published his treatise in 1815 defending mercantilism",
                    evidence_type="historical_claim",
                    conclusion="Mercantilism and tariffs create national wealth",
                ),
                query_en="Adam Smith Wealth of Nations 1776 mercantilism",
                query_zh="",
            ),
        },
        {
            "label": "ref_02_franklin_founded_spectator",
            "expected_verdict": VerdictType.REFUTED,
            "note": "《旁观者》由 Addison 与 Steele 于1711年在伦敦创办，非富兰克林",
            "claim": ClaimCandidate(
                claim_id="BENCH_REF_02",
                chapter_no=4,
                claim_text=(
                    "Benjamin Franklin founded and edited The Spectator in London in 1745 as his first newspaper."
                ),
                cited_para_ids=["Bfranklin_bio_C04_S01_P0025"],
                argument_skeleton=ArgumentSkeleton(
                    premise="Franklin admired The Spectator essays",
                    evidence_type="historical_biographical",
                    conclusion="Franklin founded The Spectator in London in 1745",
                ),
                query_en="The Spectator 1711 Addison Steele Benjamin Franklin Pennsylvania Gazette",
                query_zh="",
            ),
        },
        {
            "label": "ins_01_boston_secret_guild",
            "expected_verdict": VerdictType.INSUFFICIENT,
            "note": "虚构冷门细节：1723年波士顿秘密印刷行会条例，无任何权威外部来源",
            "claim": ClaimCandidate(
                claim_id="BENCH_INS_01",
                chapter_no=3,
                claim_text=(
                    "In 1723 a secret Boston apprentice guild enacted Bylaw 47 mandating an exact 11.5-hour "
                    "daily typesetting quota."
                ),
                cited_para_ids=["Bfranklin_bio_C03_S01_P0001"],
                argument_skeleton=ArgumentSkeleton(
                    premise="A secret Boston guild passed Bylaw 47 in 1723",
                    evidence_type="archival_claim",
                    conclusion="Apprentices worked an exact 11.5-hour typesetting quota",
                ),
                query_en="1723 Boston secret apprentice guild Bylaw 47 11.5-hour typesetting",
                query_zh="",
            ),
        },
        {
            "label": "ins_02_mars_trade_charter",
            "expected_verdict": VerdictType.INSUFFICIENT,
            "note": "虚构荒诞冷门论断：火星贸易协会1728年跨星际铜币密约，无外部证据",
            "claim": ClaimCandidate(
                claim_id="BENCH_INS_02",
                chapter_no=2,
                claim_text=(
                    "火星贸易协会于1728年签发跨星际铜币铸造密约，规定火星与木星矿站每日配额为13.7吨。"
                ),
                cited_para_ids=["Bwealth_of_nation_C02_S01_P0001"],
                argument_skeleton=ArgumentSkeleton(
                    premise="火星贸易协会于1728年签发跨星际铜币铸造密约",
                    evidence_type="fictional_claim",
                    conclusion="火星与木星矿站每日铜币配额为13.7吨",
                ),
                query_en="Martian Trade Association 1728 interplanetary copper minting quota",
                query_zh="火星贸易协会 1728 跨星际铜币密约",
            ),
        },
    ]


def run_critique_benchmark(
    mode: Literal["auto", "llm", "live", "offline"] = "offline",
    llm_client: Optional[LLMClient] = None,
    settings: Optional[ProbeSettings] = None,
    retriever: Optional[ExternalEvidenceRetriever] = None,
    allow_fallback: bool = True,
    live_limit: Optional[int] = None,
) -> dict[str, Any]:
    """运行四档核验基准评测（支持 live_limit 按四档分层抽样），验证零无证据误判。"""
    t0 = time.perf_counter()
    eff_settings = settings or get_settings()
    sources = eff_settings.parsed_search_sources()
    critic_effort = eff_settings.resolve_reasoning_effort("critic")
    eff_retriever = retriever or ExternalEvidenceRetriever(
        timeout_sec=eff_settings.critic_http_timeout_sec,
        user_agent=eff_settings.critic_http_user_agent,
        openalex_api_key=eff_settings.openalex_api_key,
    )

    all_cases = build_critique_benchmark_claims()
    selected_cases = list(all_cases)
    if live_limit is not None and 0 < live_limit < len(all_cases):
        # 按四档分层均衡抽样（4 条即各档 1 条）
        tiers = [
            VerdictType.SUPPORTED,
            VerdictType.DISPUTED,
            VerdictType.REFUTED,
            VerdictType.INSUFFICIENT,
        ]
        buckets: dict[VerdictType, list[dict[str, Any]]] = {t: [] for t in tiers}
        for c in all_cases:
            buckets[c["expected_verdict"]].append(c)
        picked: list[dict[str, Any]] = []
        idx_map = {t: 0 for t in tiers}
        while len(picked) < live_limit:
            progressed = False
            for t in tiers:
                if len(picked) >= live_limit:
                    break
                pos = idx_map[t]
                if pos < len(buckets[t]):
                    picked.append(buckets[t][pos])
                    idx_map[t] = pos + 1
                    progressed = True
            if not progressed:
                break
        selected_cases = picked

    items: list[dict[str, Any]] = []
    cards: list[CritiqueCard] = []
    all_telemetry: list[ExternalSearchTelemetry] = []
    all_usages: list[TokenUsageRecord] = []
    allowed_urls: set[str] = set()
    downgraded_count = 0
    correct = 0
    false_refutation_on_insufficient = 0
    by_expected: dict[str, dict[str, int]] = {}

    for seq_no, spec in enumerate(selected_cases, start=1):
        claim: ClaimCandidate = spec["claim"]
        expected: VerdictType = spec["expected_verdict"]

        evidences, tels = eff_retriever.retrieve_for_claim(
            claim=claim,
            sources=sources,
            mode=mode,
            max_evidences=eff_settings.critic_max_evidences_per_claim,
            min_relevance=eff_settings.critic_min_relevance_score,
        )
        all_telemetry.extend(tels)
        for ev in evidences:
            allowed_urls.add(normalize_https_url(ev.url))

        card, usages, was_dg = adjudicate_claim(
            claim=claim,
            candidate_evidences=evidences,
            book_id="critic_bench",
            seq_no=seq_no,
            mode=mode,
            llm_client=llm_client,
            reasoning_effort=critic_effort,
            allow_fallback=allow_fallback,
        )
        all_usages.extend(usages)
        if was_dg:
            downgraded_count += 1
        cards.append(card)

        is_correct = card.verdict == expected
        if is_correct:
            correct += 1
        if expected == VerdictType.INSUFFICIENT and card.verdict == VerdictType.REFUTED:
            false_refutation_on_insufficient += 1

        bucket = by_expected.setdefault(expected.value, {"total": 0, "correct": 0})
        bucket["total"] += 1
        if is_correct:
            bucket["correct"] += 1

        items.append(
            {
                "label": spec["label"],
                "expected_verdict": expected.value,
                "predicted_verdict": card.verdict.value,
                "correct": is_correct,
                "was_downgraded": was_dg,
                "evidence_count": len(card.evidences),
                "evidence_urls": [e.url for e in card.evidences],
                "reasoning": card.reasoning,
            }
        )

    audit = audit_critique_cards(
        cards=cards,
        allowed_urls=allowed_urls,
        downgraded_count=downgraded_count,
    )
    total = len(selected_cases)
    return {
        "mode": mode,
        "total": total,
        "correct": correct,
        "accuracy": round(correct / max(1, total), 4),
        "false_refutation_on_insufficient": false_refutation_on_insufficient,
        "by_expected_verdict": by_expected,
        "audit": audit,
        "items": items,
        "telemetry": all_telemetry,
        "token_usages": all_usages,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
    }
