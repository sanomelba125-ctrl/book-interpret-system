# -*- coding: utf-8 -*-
"""探针阶段核心 Pydantic v2 数据契约。"""
from enum import Enum
from typing import Any, Optional
from pydantic import BaseModel, Field, field_validator, model_validator


def truncate_quote(text: str, max_len: int = 100) -> str:
    """规范化空白并硬截断至不超过 max_len 个字符。"""
    cleaned = " ".join(text.split())
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max_len - 1] + "…"


class CopyrightPolicy(str, Enum):
    PUBLIC_DOMAIN = "PUBLIC_DOMAIN"
    RESTRICTED_SANDBOX = "RESTRICTED_SANDBOX"


class BlockType(str, Enum):
    BOOK_CONTENT = "BOOK_CONTENT"
    EXTERNAL_EXTENSION = "EXTERNAL_EXTENSION"


class VerdictType(str, Enum):
    SUPPORTED = "SUPPORTED"
    DISPUTED = "DISPUTED"
    REFUTED = "REFUTED"
    INSUFFICIENT = "INSUFFICIENT"


class ErrorType(str, Enum):
    FACT_ERROR = "FACT_ERROR"
    NUMBER_DATE_ERROR = "NUMBER_DATE_ERROR"
    ATTRIBUTION_ERROR = "ATTRIBUTION_ERROR"
    UNSUPPORTED_EXTRAPOLATION = "UNSUPPORTED_EXTRAPOLATION"


class ParagraphNode(BaseModel):
    """四级解析后的最小原文段落节点（书—章—节—段）。"""

    book_id: str
    chapter_no: int = Field(ge=1)
    section_no: int = Field(ge=1)
    para_id: str
    text: str
    char_len: int = Field(ge=0)

    @model_validator(mode="after")
    def _sync_char_len(self) -> "ParagraphNode":
        if self.char_len == 0 and self.text:
            self.char_len = len(self.text)
        return self


class KeyfactItem(BaseModel):
    """小节核心事实要点，强制绑定原文段落坐标与 <=100 字短引文。"""

    fact_id: str
    section_no: int = Field(ge=1)
    statement: str
    para_ids: list[str] = Field(default_factory=list)
    quote_snippet: str = ""

    @field_validator("quote_snippet")
    @classmethod
    def _enforce_quote_limit(cls, v: str) -> str:
        return truncate_quote(v, 100)


class GCEMBEntry(BaseModel):
    """轻量全局概念记忆表条目（Global Concept & Entity Memory Bank）。"""

    concept: str
    aliases: list[str] = Field(default_factory=list)
    first_chapter_no: int = Field(ge=1)
    first_para_id: str
    brief_def: str


class RecallLink(BaseModel):
    """跨章回溯锚点。"""

    anchor_text: str
    target_chapter_no: int = Field(ge=1)
    target_para_id: str
    reason: str = ""


class InterpretationBlock(BaseModel):
    """双源分块解读输出（严格区分原书精读与书外拓展）。"""

    block_id: str
    chapter_no: int = Field(ge=1)
    seq_no: int = Field(ge=1)
    block_type: BlockType
    content: str
    cited_para_ids: list[str] = Field(default_factory=list)
    short_quotes: list[str] = Field(default_factory=list)
    recall_links: list[RecallLink] = Field(default_factory=list)
    degraded_to_quote: bool = False
    rewrite_round: int = Field(default=0, ge=0)

    @field_validator("short_quotes")
    @classmethod
    def _enforce_short_quotes(cls, values: list[str]) -> list[str]:
        return [truncate_quote(item, 100) for item in values if item.strip()]


class ErrorSpan(BaseModel):
    """对内核验定位出的错句坐标与纠偏建议。"""

    block_id: str
    sentence_idx: int = Field(ge=0)
    sentence_text: str
    error_type: ErrorType
    evidence_para_id: Optional[str] = None
    reason: str


class FactAlignment(BaseModel):
    """第一轨对内完整性对齐条目：记录核心事实是否被解读句群覆盖及坐标。"""

    fact_id: str
    covered: bool
    matched_block_ids: list[str] = Field(default_factory=list)
    matched_sentence_idxs: list[int] = Field(default_factory=list)
    evidence_note: str = ""


class EvalReport(BaseModel):
    """第一轨对内质检评估报告（忠实度 + 完整性驱动重写；简洁度仅作观测）。"""

    faithfulness_score: float = Field(ge=0.0, le=1.0)
    completeness_score: float = Field(ge=0.0, le=1.0)
    conciseness_ratio: Optional[float] = Field(default=None, ge=0.0)
    error_spans: list[ErrorSpan] = Field(default_factory=list)
    missing_fact_ids: list[str] = Field(default_factory=list)
    fact_alignments: list[FactAlignment] = Field(default_factory=list)
    need_rewrite: bool = False


class BlockDiffRecord(BaseModel):
    """单轮坐标级局部重写的前后文本与 unified diff 留痕。"""

    round_no: int = Field(ge=1)
    block_id: str
    before_content: str
    after_content: str
    unified_diff: str
    targeted_error_types: list[str] = Field(default_factory=list)
    added_fact_ids: list[str] = Field(default_factory=list)
    degraded_to_quote: bool = False
    changed: bool = True


class EvidenceItem(BaseModel):
    """外部检索证据快照（URL 仅允许由 Python 从 API 响应直接固化）。"""

    evidence_id: str
    source: str
    title: str
    url: str
    snippet: str
    relevance_score: float = Field(default=0.0, ge=0.0, le=1.0)


class ArgumentSkeleton(BaseModel):
    """修辞去噪后的扁平论证骨架。"""

    premise: str
    evidence_type: str
    conclusion: str


class CritiqueCard(BaseModel):
    """第二轨对外批判核验卡片，内置无权威证据严禁判伪护栏。"""

    card_id: str
    chapter_no: int = Field(ge=1)
    claim_text: str
    argument_skeleton: ArgumentSkeleton
    verdict: VerdictType
    reasoning: str
    evidences: list[EvidenceItem] = Field(default_factory=list)

    @model_validator(mode="after")
    def _guard_refuted_requires_evidence(self) -> "CritiqueCard":
        if self.verdict != VerdictType.INSUFFICIENT and not self.evidences:
            self.verdict = VerdictType.INSUFFICIENT
            if "自动降级" not in self.reasoning:
                self.reasoning = (
                    f"{self.reasoning}（系统防误判护栏：缺少外部权威证据，已自动降级为证据不足）"
                ).strip()
        return self


class TokenUsageRecord(BaseModel):
    """单环节或整章 Token 与费用统计。"""

    stage: str
    model: str
    prompt_tokens: int = Field(default=0, ge=0)
    cache_hit_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    cost_cny: float = Field(default=0.0, ge=0.0)
    reasoning_chars: int = Field(default=0, ge=0)
    attempts: int = Field(default=1, ge=1)
    elapsed_ms: float = Field(default=0.0, ge=0.0)
    ttft_ms: float = Field(default=0.0, ge=0.0)
    fallback_used: bool = False


class PerturbationSample(BaseModel):
    """第一轨忠实度对抗扰动基准样本。"""

    sample_id: str
    book_id: str
    chapter_no: int = Field(ge=1)
    para_id: str
    fact_id: str
    source_type: str = "corpus_english"
    label_has_error: bool
    perturbation_type: str
    expected_error_type: Optional[ErrorType] = None
    original_sentence: str
    candidate_sentence: str
    mutation_note: str = ""
    source_quote: str = ""

    @field_validator("source_quote")
    @classmethod
    def _enforce_source_quote_limit(cls, v: str) -> str:
        return truncate_quote(v, 100)


class PerturbationEvalItem(BaseModel):
    """单条对抗扰动样本的检测判定结果。"""

    sample: PerturbationSample
    predicted_has_error: bool
    predicted_error_type: Optional[str] = None
    reason: str = ""
    correct: bool
    elapsed_ms: float = 0.0


class PerturbationBenchmarkReport(BaseModel):
    """第一轨对抗扰动评测汇总报告。"""

    mode: str
    total: int
    positives: int
    negatives: int
    tp: int
    fp: int
    tn: int
    fn: int
    accuracy: float
    precision: float
    recall: float
    f1: float
    false_positive_rate: float
    by_type: dict[str, dict[str, Any]] = Field(default_factory=dict)
    items: list[PerturbationEvalItem] = Field(default_factory=list)
    token_usages: list[TokenUsageRecord] = Field(default_factory=list)


class ExternalSearchTelemetry(BaseModel):
    """外部检索接口（Wikipedia / OpenAlex / Crossref）单次查询遥测记录。"""

    source: str
    query: str
    status_code: int = 0
    hit_count: int = 0
    elapsed_ms: float = 0.0
    ok: bool = True
    error: str = ""


class ClaimCandidate(BaseModel):
    """第二轨从章节论述中抽取出的可核验核心主张及双语检索词。"""

    claim_id: str
    chapter_no: int = Field(ge=1)
    claim_text: str
    cited_para_ids: list[str] = Field(default_factory=list)
    argument_skeleton: ArgumentSkeleton
    query_en: str = ""
    query_zh: str = ""


class CritiqueAuditSummary(BaseModel):
    """第二轨批判核验卡片质量与反编造 URL 审计汇总。"""

    total_cards: int = 0
    verdict_counts: dict[str, int] = Field(default_factory=dict)
    total_evidences: int = 0
    unique_urls: int = 0
    refuted_without_evidence: int = 0
    unverified_url_count: int = 0
    non_https_url_count: int = 0
    downgraded_count: int = 0
    max_card_id_len: int = 0
    passed: bool = True
