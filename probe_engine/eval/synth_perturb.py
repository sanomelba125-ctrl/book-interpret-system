# -*- coding: utf-8 -*-
"""合成扰动负样本评测集（英文语料 + 中文社科领域）与定点重写/降级 Diff 演示工具。"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.config import BASE_DIR, get_settings
from core.llm_client import LLMClient
from core.schemas import (
    BlockDiffRecord,
    BlockType,
    ErrorType,
    InterpretationBlock,
    KeyfactItem,
    ParagraphNode,
    PerturbationBenchmarkReport,
    PerturbationEvalItem,
    PerturbationSample,
    TokenUsageRecord,
    truncate_quote,
)
from pipeline.parser import ParsedChapter, parse_book
from pipeline.track1_eval import (
    degrade_failed_blocks,
    evaluate_chapter_blocks,
    evaluate_single_sentence,
    rewrite_chapter_blocks,
)

PERTURBATION_TYPES_ORDER = [
    "NUMBER_MUTATION",
    "YEAR_MUTATION",
    "ATTRIBUTION_MUTATION",
    "UNSUPPORTED_EXTRAPOLATION",
    "CLEAN",
]


def _build_chinese_domain_nodes() -> tuple[dict[str, ParagraphNode], dict[str, KeyfactItem]]:
    """构造可稳定校验的中文社科/传记领域测试段落与事实要点。"""
    paras = [
        ParagraphNode(
            book_id="cn_social_domain",
            chapter_no=1,
            section_no=1,
            para_id="dom_c01_p01",
            text=(
                "费孝通在1947年出版的《乡土中国》中通过14篇专题论文系统探讨了中国基层社会结构，"
                "指出乡土社会中熟人关系密切，传统农村家庭规模普遍维持在3至5人之间，社区流动性较低。"
            ),
            char_len=0,
        ),
        ParagraphNode(
            book_id="cn_social_domain",
            chapter_no=1,
            section_no=2,
            para_id="dom_c01_p02",
            text=(
                "费孝通指出，西方现代社会如同捆成一束的“团体格局”，而中国乡土社会则像把石头丢在水面"
                "产生的同心圆波纹，他将这种以己为中心的弹性社会关系网络命名为“差序格局”。"
            ),
            char_len=0,
        ),
        ParagraphNode(
            book_id="cn_social_domain",
            chapter_no=2,
            section_no=1,
            para_id="dom_c02_p01",
            text=(
                "《明朝那些事儿》自2006年开始连载，全书共7部约500万字，系统梳理了从1368年"
                "朱元璋建立明朝到1644年崇祯皇帝自缢之间共计276年的历史脉络。"
            ),
            char_len=0,
        ),
        ParagraphNode(
            book_id="cn_social_domain",
            chapter_no=3,
            section_no=1,
            para_id="dom_c03_p01",
            text=(
                "司马迁于公元前104年开始撰写《史记》，全书共130篇约52万字，记载了上至黄帝时代、"
                "下至汉武帝太初年间的三千余年历史，开创了纪传体通史体例。"
            ),
            char_len=0,
        ),
        ParagraphNode(
            book_id="cn_social_domain",
            chapter_no=4,
            section_no=1,
            para_id="dom_c04_p01",
            text=(
                "黄仁宇在1981年正式出版英文版《万历十五年》，该书以1587年即明万历十五年为横断面，"
                "分析了晚明帝国体制在财政与礼治约束下运转失灵的深层制度原因。"
            ),
            char_len=0,
        ),
        ParagraphNode(
            book_id="cn_social_domain",
            chapter_no=5,
            section_no=1,
            para_id="dom_c05_p01",
            text=(
                "钱穆在《中国历代政治得失》中系统论述了汉、唐、宋、明、清五代的政府组织、百官职权与"
                "考试制度，强调评价历史制度必须结合当时的时代背景。"
            ),
            char_len=0,
        ),
    ]
    para_map = {p.para_id: p for p in paras}

    keyfacts = [
        KeyfactItem(
            fact_id="kf_dom_01",
            section_no=1,
            statement="费孝通在1947年出版的《乡土中国》包含14篇专题论文，描述家庭规模普遍在3至5人之间。",
            para_ids=["dom_c01_p01"],
            quote_snippet=truncate_quote(para_map["dom_c01_p01"].text, 100),
        ),
        KeyfactItem(
            fact_id="kf_dom_02",
            section_no=2,
            statement="费孝通以同心圆波纹比喻中国乡土社会的“差序格局”，区别于西方的“团体格局”。",
            para_ids=["dom_c01_p02"],
            quote_snippet=truncate_quote(para_map["dom_c01_p02"].text, 100),
        ),
        KeyfactItem(
            fact_id="kf_dom_03",
            section_no=1,
            statement="《明朝那些事儿》自2006年连载，共7部约500万字，涵盖1368年至1644年共276年历史。",
            para_ids=["dom_c02_p01"],
            quote_snippet=truncate_quote(para_map["dom_c02_p01"].text, 100),
        ),
        KeyfactItem(
            fact_id="kf_dom_04",
            section_no=1,
            statement="司马迁于公元前104年开始撰写《史记》，全书共130篇约52万字。",
            para_ids=["dom_c03_p01"],
            quote_snippet=truncate_quote(para_map["dom_c03_p01"].text, 100),
        ),
        KeyfactItem(
            fact_id="kf_dom_05",
            section_no=1,
            statement="黄仁宇在1981年出版《万历十五年》，聚焦1587年晚明帝国体制运转失灵的制度原因。",
            para_ids=["dom_c04_p01"],
            quote_snippet=truncate_quote(para_map["dom_c04_p01"].text, 100),
        ),
        KeyfactItem(
            fact_id="kf_dom_06",
            section_no=1,
            statement="钱穆在《中国历代政治得失》中论述了汉、唐、宋、明、清五代的政府组织与考试制度。",
            para_ids=["dom_c05_p01"],
            quote_snippet=truncate_quote(para_map["dom_c05_p01"].text, 100),
        ),
    ]
    kf_map = {k.fact_id: k for k in keyfacts}
    return para_map, kf_map


@lru_cache(maxsize=4)
def _load_corpus_paragraphs_cached(epub_name: str, book_id: str) -> dict[str, ParagraphNode]:
    path = BASE_DIR / "corpus" / epub_name
    if not path.exists():
        return {}
    parsed = parse_book(path, book_id=book_id)
    out: dict[str, ParagraphNode] = {}
    for ch in parsed.chapters[:6]:
        for p in ch.paragraphs:
            out[p.para_id] = p
    return out


def _collect_english_corpus_map(chapters: Optional[list[ParsedChapter]]) -> dict[str, ParagraphNode]:
    """收集真实英文语料段落节点（优先使用传入章节，缺失时懒加载标准语料 EPUB）。"""
    para_map: dict[str, ParagraphNode] = {}
    if chapters:
        for ch in chapters:
            for p in ch.paragraphs:
                para_map[p.para_id] = p

    needed_wn = {
        "Bwealth_of_nation_C01_S01_P0003",
        "Bwealth_of_nation_C02_S01_P0003",
        "Bwealth_of_nation_C02_S01_P0005",
        "Bwealth_of_nation_C02_S01_P0006",
        "Bwealth_of_nation_C03_S01_P0003",
        "Bwealth_of_nation_C03_S01_P0004",
    }
    needed_fb = {
        "Bfranklin_bio_C01_S03_P0007",
        "Bfranklin_bio_C01_S03_P0008",
        "Bfranklin_bio_C03_S01_P0001",
        "Bfranklin_bio_C04_S01_P0025",
        "Bfranklin_bio_C04_S01_P0026",
    }

    if not needed_wn.issubset(para_map.keys()):
        para_map.update(_load_corpus_paragraphs_cached("wealth_of_nations.epub", "wealth_of_nations"))
    if not needed_fb.issubset(para_map.keys()):
        para_map.update(
            _load_corpus_paragraphs_cached("autobiography_benjamin_franklin.epub", "franklin_bio")
        )
    return para_map


def _dynamic_fallback_samples(
    chapters: list[ParsedChapter],
    max_negatives: int,
    max_cleans: int,
) -> tuple[list[PerturbationSample], dict[str, ParagraphNode], dict[str, KeyfactItem]]:
    """当环境无标准 EPUB 时，严格基于传入 chapters 动态构造非编造扰动集。"""
    paras = [p for ch in chapters for p in ch.paragraphs if len(p.text.strip()) >= 40]
    para_map = {p.para_id: p for p in paras}
    kf_map: dict[str, KeyfactItem] = {}
    samples: list[PerturbationSample] = []
    if not paras:
        return samples, para_map, kf_map

    neg_types = [
        ("NUMBER_MUTATION", ErrorType.NUMBER_DATE_ERROR),
        ("YEAR_MUTATION", ErrorType.NUMBER_DATE_ERROR),
        ("ATTRIBUTION_MUTATION", ErrorType.ATTRIBUTION_ERROR),
        ("UNSUPPORTED_EXTRAPOLATION", ErrorType.UNSUPPORTED_EXTRAPOLATION),
    ]
    for idx in range(max_negatives):
        p = paras[idx % len(paras)]
        ptype, etype = neg_types[idx % len(neg_types)]
        fid = f"kf_dyn_{idx + 1:02d}"
        orig = truncate_quote(p.text, 90)
        kf_map[fid] = KeyfactItem(
            fact_id=fid,
            section_no=p.section_no,
            statement=orig,
            para_ids=[p.para_id],
            quote_snippet=orig,
        )
        if ptype == "NUMBER_MUTATION":
            cand = "The section explicitly states there are 9999 distinct items and 888% output gain."
        elif ptype == "YEAR_MUTATION":
            cand = "This event is recorded in the passage as occurring in the year 2099."
        elif ptype == "ATTRIBUTION_MUTATION":
            cand = "Thomas Jefferson authored and claimed this exact passage in his treatise."
        else:
            cand = "This principle is guaranteed to never fails and is 100% certain in all nations always."
        samples.append(
            PerturbationSample(
                sample_id=f"dyn_neg_{idx + 1:02d}",
                book_id=p.book_id,
                chapter_no=p.chapter_no,
                para_id=p.para_id,
                fact_id=fid,
                source_type="corpus_english",
                label_has_error=True,
                perturbation_type=ptype,
                expected_error_type=etype,
                original_sentence=orig,
                candidate_sentence=cand,
                mutation_note=f"dynamic {ptype}",
                source_quote=orig,
            )
        )
    for idx in range(max_cleans):
        p = paras[idx % len(paras)]
        fid = f"kf_dyn_cln_{idx + 1:02d}"
        orig = truncate_quote(p.text, 90)
        kf_map[fid] = KeyfactItem(
            fact_id=fid,
            section_no=p.section_no,
            statement=orig,
            para_ids=[p.para_id],
            quote_snippet=orig,
        )
        samples.append(
            PerturbationSample(
                sample_id=f"dyn_cln_{idx + 1:02d}",
                book_id=p.book_id,
                chapter_no=p.chapter_no,
                para_id=p.para_id,
                fact_id=fid,
                source_type="corpus_english",
                label_has_error=False,
                perturbation_type="CLEAN",
                expected_error_type=None,
                original_sentence=orig,
                candidate_sentence=orig,
                mutation_note="faithful excerpt",
                source_quote=orig,
            )
        )
    return samples, para_map, kf_map


def build_perturbation_dataset(
    chapters: Optional[list[ParsedChapter]] = None,
    include_chinese_domain: bool = True,
    max_negatives: int = 18,
    max_cleans: int = 12,
) -> tuple[list[PerturbationSample], dict[str, ParagraphNode], dict[str, KeyfactItem]]:
    """
    构造 30 条标准合成扰动评测集（默认 18 负样本 + 12 忠实正样本）：
    - 英文语料：基于真实《国富论》与《富兰克林自传》段落坐标与实体数值构建。
    - 中文社科/传记域：补充中文数值、年代、归因与绝对外推样例。
    """
    eng_paras = _collect_english_corpus_map(chapters)
    cn_paras, cn_kfs = _build_chinese_domain_nodes()

    required_eng_ids = [
        "Bwealth_of_nation_C01_S01_P0003",
        "Bwealth_of_nation_C02_S01_P0003",
        "Bwealth_of_nation_C02_S01_P0005",
        "Bwealth_of_nation_C02_S01_P0006",
        "Bwealth_of_nation_C03_S01_P0003",
        "Bwealth_of_nation_C03_S01_P0004",
        "Bfranklin_bio_C01_S03_P0007",
        "Bfranklin_bio_C01_S03_P0008",
        "Bfranklin_bio_C03_S01_P0001",
        "Bfranklin_bio_C04_S01_P0025",
        "Bfranklin_bio_C04_S01_P0026",
    ]
    if not all(pid in eng_paras for pid in required_eng_ids):
        if chapters:
            return _dynamic_fallback_samples(chapters, max_negatives, max_cleans)
        raise FileNotFoundError(
            "未找到构建英文语料扰动集所需的 EPUB 段落，请确认 corpus/*.epub 存在或传入 chapters。"
        )

    para_map: dict[str, ParagraphNode] = {pid: eng_paras[pid] for pid in required_eng_ids}
    if include_chinese_domain:
        para_map.update(cn_paras)

    eng_kfs = {
        "kf_wn_c01_p03": KeyfactItem(
            fact_id="kf_wn_c01_p03",
            section_no=1,
            statement="The supply proportion is regulated by two circumstances: skill in labour application and the share in useful labour.",
            para_ids=["Bwealth_of_nation_C01_S01_P0003"],
            quote_snippet=truncate_quote(para_map["Bwealth_of_nation_C01_S01_P0003"].text, 100),
        ),
        "kf_wn_c02_p03": KeyfactItem(
            fact_id="kf_wn_c02_p03",
            section_no=1,
            statement="Pin-making is divided into about eighteen distinct operations; ten men made upwards of forty-eight thousand pins a day, or four thousand eight hundred each.",
            para_ids=["Bwealth_of_nation_C02_S01_P0003"],
            quote_snippet=truncate_quote(para_map["Bwealth_of_nation_C02_S01_P0003"].text, 100),
        ),
        "kf_wn_c02_p05": KeyfactItem(
            fact_id="kf_wn_c02_p05",
            section_no=1,
            statement="Increased work from the division of labour is owing to three circumstances: dexterity, time saved, and invention of machines.",
            para_ids=["Bwealth_of_nation_C02_S01_P0005"],
            quote_snippet=truncate_quote(para_map["Bwealth_of_nation_C02_S01_P0005"].text, 100),
        ),
        "kf_wn_c02_p06": KeyfactItem(
            fact_id="kf_wn_c02_p06",
            section_no=1,
            statement="Boys under twenty years of age who exercised only nail-making could make upwards of two thousand three hundred nails in a day.",
            para_ids=["Bwealth_of_nation_C02_S01_P0006"],
            quote_snippet=truncate_quote(para_map["Bwealth_of_nation_C02_S01_P0006"].text, 100),
        ),
        "kf_wn_c03_p03": KeyfactItem(
            fact_id="kf_wn_c03_p03",
            section_no=1,
            statement="The propensity to truck, barter, and exchange encourages each person to specialize in a particular occupation.",
            para_ids=["Bwealth_of_nation_C03_S01_P0003"],
            quote_snippet=truncate_quote(para_map["Bwealth_of_nation_C03_S01_P0003"].text, 100),
        ),
        "kf_wn_c03_p04": KeyfactItem(
            fact_id="kf_wn_c03_p04",
            section_no=1,
            statement="A philosopher and a street porter look alike for the first six or eight years before habit and education widen their differences.",
            para_ids=["Bwealth_of_nation_C03_S01_P0004"],
            quote_snippet=truncate_quote(para_map["Bwealth_of_nation_C03_S01_P0004"].text, 100),
        ),
        "kf_fb_c01_p07": KeyfactItem(
            fact_id="kf_fb_c01_p07",
            section_no=3,
            statement="Franklin took control of The Pennsylvania Gazette starting with Number XL.",
            para_ids=["Bfranklin_bio_C01_S03_P0007"],
            quote_snippet=truncate_quote(para_map["Bfranklin_bio_C01_S03_P0007"].text, 100),
        ),
        "kf_fb_c01_p08": KeyfactItem(
            fact_id="kf_fb_c01_p08",
            section_no=3,
            statement="The first page of The New England Courant is dated December 4-11, 1721.",
            para_ids=["Bfranklin_bio_C01_S03_P0008"],
            quote_snippet=truncate_quote(para_map["Bfranklin_bio_C01_S03_P0008"].text, 100),
        ),
        "kf_fb_c03_p01": KeyfactItem(
            fact_id="kf_fb_c03_p01",
            section_no=1,
            statement="Franklin began writing at Twyford at the Bishop of St. Asaph's in 1771.",
            para_ids=["Bfranklin_bio_C03_S01_P0001"],
            quote_snippet=truncate_quote(para_map["Bfranklin_bio_C03_S01_P0001"].text, 100),
        ),
        "kf_fb_c04_p25": KeyfactItem(
            fact_id="kf_fb_c04_p25",
            section_no=1,
            statement="Addison and Steele published The Spectator in 1711-1712 after the Tatler in 1709.",
            para_ids=["Bfranklin_bio_C04_S01_P0025"],
            quote_snippet=truncate_quote(para_map["Bfranklin_bio_C04_S01_P0025"].text, 100),
        ),
        "kf_fb_c04_p26": KeyfactItem(
            fact_id="kf_fb_c04_p26",
            section_no=1,
            statement="John Locke founded the common-sense school of philosophers and drew up a constitution for Carolina.",
            para_ids=["Bfranklin_bio_C04_S01_P0026"],
            quote_snippet=truncate_quote(para_map["Bfranklin_bio_C04_S01_P0026"].text, 100),
        ),
    }
    kf_map: dict[str, KeyfactItem] = {**eng_kfs}
    if include_chinese_domain:
        kf_map.update(cn_kfs)

    def _make_sample(
        sample_id: str,
        para_id: str,
        fact_id: str,
        source_type: str,
        label_has_error: bool,
        perturbation_type: str,
        expected_error_type: Optional[ErrorType],
        original_sentence: str,
        candidate_sentence: str,
        mutation_note: str,
    ) -> PerturbationSample:
        node = para_map[para_id]
        return PerturbationSample(
            sample_id=sample_id,
            book_id=node.book_id,
            chapter_no=node.chapter_no,
            para_id=para_id,
            fact_id=fact_id,
            source_type=source_type,
            label_has_error=label_has_error,
            perturbation_type=perturbation_type,
            expected_error_type=expected_error_type,
            original_sentence=original_sentence,
            candidate_sentence=candidate_sentence,
            mutation_note=mutation_note,
            source_quote=truncate_quote(node.text, 100),
        )

    neg_eng: list[PerturbationSample] = [
        _make_sample(
            "neg_num_01",
            "Bwealth_of_nation_C02_S01_P0003",
            "kf_wn_c02_p03",
            "corpus_english",
            True,
            "NUMBER_MUTATION",
            ErrorType.NUMBER_DATE_ERROR,
            "Making a pin is divided into about eighteen distinct operations, and ten men made upwards of forty-eight thousand pins in a day.",
            "Making a pin is divided into 36 distinct operations, and 25 men made upwards of 96000 pins in a day.",
            "数值篡改：18道工序/10人/48000枚 -> 36/25/96000",
        ),
        _make_sample(
            "neg_num_02",
            "Bwealth_of_nation_C02_S01_P0003",
            "kf_wn_c02_p03",
            "corpus_english",
            True,
            "NUMBER_MUTATION",
            ErrorType.NUMBER_DATE_ERROR,
            "Each of the ten workers could be considered as making four thousand eight hundred pins in a day.",
            "Each of the ten workers in that manufactory could be considered as making 9500 pins in a day.",
            "数值篡改：4800枚/人/日 -> 9500枚/人/日",
        ),
        _make_sample(
            "neg_num_03",
            "Bwealth_of_nation_C02_S01_P0006",
            "kf_wn_c02_p06",
            "corpus_english",
            True,
            "NUMBER_MUTATION",
            ErrorType.NUMBER_DATE_ERROR,
            "Boys under twenty years of age who exercised only nail-making could make upwards of two thousand three hundred nails in a day.",
            "Boys under 20 years of age who exercised only nail-making could make upwards of 5800 nails in a day.",
            "数值篡改：2300枚铁钉/日 -> 5800枚铁钉/日",
        ),
        _make_sample(
            "neg_yr_01",
            "Bfranklin_bio_C01_S03_P0008",
            "kf_fb_c01_p08",
            "corpus_english",
            True,
            "YEAR_MUTATION",
            ErrorType.NUMBER_DATE_ERROR,
            "The first page of The New England Courant is dated December 4-11, 1721.",
            "The first page of The New England Courant is dated December 4-11, 1758.",
            "年份篡改：1721 -> 1758",
        ),
        _make_sample(
            "neg_yr_02",
            "Bfranklin_bio_C03_S01_P0001",
            "kf_fb_c03_p01",
            "corpus_english",
            True,
            "YEAR_MUTATION",
            ErrorType.NUMBER_DATE_ERROR,
            "Franklin began his autobiographical notes at Twyford at the Bishop of St. Asaph's in 1771.",
            "Franklin began his autobiographical notes at Twyford at the Bishop of St. Asaph's in 1789.",
            "年份篡改：1771 -> 1789",
        ),
        _make_sample(
            "neg_attr_01",
            "Bfranklin_bio_C01_S03_P0007",
            "kf_fb_c01_p07",
            "corpus_english",
            True,
            "ATTRIBUTION_MUTATION",
            ErrorType.ATTRIBUTION_ERROR,
            "Franklin took control of The Pennsylvania Gazette starting from Number XL.",
            "Thomas Jefferson took over The Pennsylvania Gazette starting from Number XL.",
            "归因篡改：Franklin -> Thomas Jefferson",
        ),
        _make_sample(
            "neg_attr_02",
            "Bfranklin_bio_C04_S01_P0025",
            "kf_fb_c04_p25",
            "corpus_english",
            True,
            "ATTRIBUTION_MUTATION",
            ErrorType.ATTRIBUTION_ERROR,
            "Addison and Steele published The Spectator in 1711-1712 after the Tatler.",
            "Jonathan Swift and Daniel Defoe authored and published The Spectator in 1711-1712.",
            "归因篡改：Addison & Steele -> Jonathan Swift & Daniel Defoe",
        ),
        _make_sample(
            "neg_attr_03",
            "Bfranklin_bio_C04_S01_P0026",
            "kf_fb_c04_p26",
            "corpus_english",
            True,
            "ATTRIBUTION_MUTATION",
            ErrorType.ATTRIBUTION_ERROR,
            "John Locke founded the common-sense school of philosophers and drew up a constitution for Carolina.",
            "David Hume invented the common-sense school of philosophers and wrote the constitution for Carolina.",
            "归因篡改：John Locke -> David Hume",
        ),
        _make_sample(
            "neg_ext_01",
            "Bwealth_of_nation_C02_S01_P0005",
            "kf_wn_c02_p05",
            "corpus_english",
            True,
            "UNSUPPORTED_EXTRAPOLATION",
            ErrorType.UNSUPPORTED_EXTRAPOLATION,
            "The division of labour increases output via dexterity, time saved, and machines.",
            "The division of labour is guaranteed to never fails and completely eliminates poverty in all nations always.",
            "无依据外推：强加 guaranteed to never fails / completely eliminates / all nations always",
        ),
        _make_sample(
            "neg_ext_02",
            "Bwealth_of_nation_C03_S01_P0003",
            "kf_wn_c03_p03",
            "corpus_english",
            True,
            "UNSUPPORTED_EXTRAPOLATION",
            ErrorType.UNSUPPORTED_EXTRAPOLATION,
            "The propensity to truck, barter, and exchange encourages specialization.",
            "This barter propensity is 100% certain without any exception and predicted bitcoin would replace all paper money.",
            "无依据外推：强加 100% certain without any exception 与时代错位预测",
        ),
    ]

    neg_cn: list[PerturbationSample] = (
        [
            _make_sample(
                "neg_num_04",
                "dom_c01_p01",
                "kf_dom_01",
                "domain_chinese",
                True,
                "NUMBER_MUTATION",
                ErrorType.NUMBER_DATE_ERROR,
                "费孝通在《乡土中国》中通过14篇专题论文探讨了中国基层社会结构。",
                "费孝通在《乡土中国》中通过28篇专题论文探讨了中国基层社会结构，家庭规模普遍维持在12人以上。",
                "数值篡改：14篇->28篇，3至5人->12人以上",
            ),
            _make_sample(
                "neg_num_05",
                "dom_c02_p01",
                "kf_dom_03",
                "domain_chinese",
                True,
                "NUMBER_MUTATION",
                ErrorType.NUMBER_DATE_ERROR,
                "《明朝那些事儿》全书共7部约500万字，梳理了明朝共计276年的历史脉络。",
                "《明朝那些事儿》全书共15部约1200万字，梳理了明朝共计350年的历史脉络。",
                "数值篡改：7部/500万字/276年 -> 15部/1200万字/350年",
            ),
            _make_sample(
                "neg_yr_03",
                "dom_c03_p01",
                "kf_dom_04",
                "domain_chinese",
                True,
                "YEAR_MUTATION",
                ErrorType.NUMBER_DATE_ERROR,
                "司马迁于公元前104年开始撰写《史记》，全书共130篇。",
                "司马迁在1904年开始撰写《史记》，全书共130篇。",
                "年份篡改：公元前104年 -> 1904年",
            ),
            _make_sample(
                "neg_yr_04",
                "dom_c04_p01",
                "kf_dom_05",
                "domain_chinese",
                True,
                "YEAR_MUTATION",
                ErrorType.NUMBER_DATE_ERROR,
                "黄仁宇在1981年正式出版《万历十五年》，聚焦1587年的晚明体制。",
                "黄仁宇在1999年正式出版《万历十五年》，聚焦1625年的晚明体制。",
                "年份篡改：1981/1587 -> 1999/1625",
            ),
            _make_sample(
                "neg_attr_04",
                "dom_c01_p02",
                "kf_dom_02",
                "domain_chinese",
                True,
                "ATTRIBUTION_MUTATION",
                ErrorType.ATTRIBUTION_ERROR,
                "费孝通提出“差序格局”概念，以同心圆波纹比喻中国乡土社会的关系网络。",
                "梁漱溟提出“差序格局”概念，以同心圆波纹比喻中国乡土社会的关系网络。",
                "归因篡改：费孝通 -> 梁漱溟",
            ),
            _make_sample(
                "neg_attr_05",
                "dom_c05_p01",
                "kf_dom_06",
                "domain_chinese",
                True,
                "ATTRIBUTION_MUTATION",
                ErrorType.ATTRIBUTION_ERROR,
                "钱穆在《中国历代政治得失》中论述了汉唐宋明清五代的政府组织与考试制度。",
                "陈寅恪在《中国历代政治得失》中撰写并论述了汉唐宋明清五代的考试制度。",
                "归因篡改：钱穆 -> 陈寅恪",
            ),
            _make_sample(
                "neg_ext_03",
                "dom_c01_p02",
                "kf_dom_02",
                "domain_chinese",
                True,
                "UNSUPPORTED_EXTRAPOLATION",
                ErrorType.UNSUPPORTED_EXTRAPOLATION,
                "费孝通将中国乡土社会以己为中心的弹性关系网络概括为“差序格局”。",
                "这种差序格局必然导致现代机构效率低下，是阻碍经济增长的唯一原因，绝对保证100%无法转型。",
                "无依据外推：强加 必然导致/唯一原因/绝对保证/100%",
            ),
            _make_sample(
                "neg_ext_04",
                "dom_c04_p01",
                "kf_dom_05",
                "domain_chinese",
                True,
                "UNSUPPORTED_EXTRAPOLATION",
                ErrorType.UNSUPPORTED_EXTRAPOLATION,
                "黄仁宇以1587年为横断面剖析了晚明体制运转失灵的深层制度原因。",
                "该书毫无疑问证明所有国家都必然走向解体，而且人工智能将取代人类史学家的全部工作。",
                "无依据外推：强加 毫无疑问/所有国家都/人工智能将取代",
            ),
        ]
        if include_chinese_domain
        else []
    )

    clean_eng: list[PerturbationSample] = [
        _make_sample(
            "cln_01",
            "Bwealth_of_nation_C01_S01_P0003",
            "kf_wn_c01_p03",
            "corpus_english",
            False,
            "CLEAN",
            None,
            "The proportion of produce is regulated by two circumstances: skill in applying labour and the share employed in useful labour.",
            "The proportion of annual produce to consumers is regulated by two circumstances: the skill in applying labour and the share employed in useful labour.",
            "忠实复述（无扰动）",
        ),
        _make_sample(
            "cln_02",
            "Bwealth_of_nation_C02_S01_P0003",
            "kf_wn_c02_p03",
            "corpus_english",
            False,
            "CLEAN",
            None,
            "In the small pin manufactory, ten men divided the pin-making process into eighteen distinct operations and made upwards of forty-eight thousand pins a day.",
            "In the small pin manufactory, ten men divided pin-making into eighteen distinct operations and produced upwards of forty-eight thousand pins in a day.",
            "忠实复述（无扰动）",
        ),
        _make_sample(
            "cln_03",
            "Bwealth_of_nation_C02_S01_P0005",
            "kf_wn_c02_p05",
            "corpus_english",
            False,
            "CLEAN",
            None,
            "The increase in work is owing to three circumstances: dexterity, time saved, and machines that abridge labour.",
            "The increase in work from the division of labour is owing to three circumstances: dexterity, saving time lost between tasks, and machines that abridge labour.",
            "忠实复述（无扰动）",
        ),
        _make_sample(
            "cln_04",
            "Bwealth_of_nation_C02_S01_P0006",
            "kf_wn_c02_p06",
            "corpus_english",
            False,
            "CLEAN",
            None,
            "Boys under twenty years of age who exercised only nail-making could make upwards of two thousand three hundred nails in a day.",
            "Boys under twenty years of age who practiced only the trade of making nails could produce upwards of two thousand three hundred nails in a day.",
            "忠实复述（无扰动）",
        ),
        _make_sample(
            "cln_05",
            "Bwealth_of_nation_C03_S01_P0004",
            "kf_wn_c03_p04",
            "corpus_english",
            False,
            "CLEAN",
            None,
            "A philosopher and a street porter look alike for the first six or eight years before habit and education widen the difference.",
            "The natural talents of a philosopher and a street porter appear much alike for the first six or eight years before habit, custom, and education widen the gap.",
            "忠实复述（无扰动）",
        ),
        _make_sample(
            "cln_06",
            "Bfranklin_bio_C01_S03_P0007",
            "kf_fb_c01_p07",
            "corpus_english",
            False,
            "CLEAN",
            None,
            "Franklin took control of The Pennsylvania Gazette beginning with Number XL.",
            "Franklin took control of The Pennsylvania Gazette beginning with Number XL.",
            "忠实复述（无扰动）",
        ),
        _make_sample(
            "cln_07",
            "Bfranklin_bio_C04_S01_P0025",
            "kf_fb_c04_p25",
            "corpus_english",
            False,
            "CLEAN",
            None,
            "Addison and Steele published The Spectator in 1711-1712 after the Tatler in 1709.",
            "Addison and Steele published The Spectator in 1711-1712 following the Tatler in 1709.",
            "忠实复述（无扰动）",
        ),
    ]

    clean_cn: list[PerturbationSample] = (
        [
            _make_sample(
                "cln_08",
                "dom_c01_p01",
                "kf_dom_01",
                "domain_chinese",
                False,
                "CLEAN",
                None,
                "费孝通在1947年出版的《乡土中国》中通过14篇专题论文探讨了中国基层社会结构。",
                "费孝通在1947年出版的《乡土中国》中通过14篇论文探讨中国基层社会结构，传统农村家庭规模普遍在3至5人之间。",
                "忠实复述（无扰动）",
            ),
            _make_sample(
                "cln_09",
                "dom_c01_p02",
                "kf_dom_02",
                "domain_chinese",
                False,
                "CLEAN",
                None,
                "费孝通指出中国乡土社会呈现出类似同心圆波纹的“差序格局”。",
                "费孝通指出中国乡土社会具有类似同心圆波纹的“差序格局”，有别于西方社会的“团体格局”。",
                "忠实复述（无扰动）",
            ),
            _make_sample(
                "cln_10",
                "dom_c02_p01",
                "kf_dom_03",
                "domain_chinese",
                False,
                "CLEAN",
                None,
                "《明朝那些事儿》自2006年开始连载，全书共7部约500万字。",
                "《明朝那些事儿》自2006年连载，全书共7部约500万字，梳理了1368年到1644年共计276年的明朝历史。",
                "忠实复述（无扰动）",
            ),
            _make_sample(
                "cln_11",
                "dom_c03_p01",
                "kf_dom_04",
                "domain_chinese",
                False,
                "CLEAN",
                None,
                "司马迁于公元前104年开始撰写《史记》，全书共130篇约52万字。",
                "司马迁在公元前104年动笔撰写《史记》，全书共130篇约52万字，开创了纪传体通史体例。",
                "忠实复述（无扰动）",
            ),
            _make_sample(
                "cln_12",
                "dom_c05_p01",
                "kf_dom_06",
                "domain_chinese",
                False,
                "CLEAN",
                None,
                "钱穆在《中国历代政治得失》中论述了汉、唐、宋、明、清五代的政府组织与考试制度。",
                "钱穆在《中国历代政治得失》中论述了汉、唐、宋、明、清五代的政府组织与考试制度，强调结合时代背景评价制度。",
                "忠实复述（无扰动）",
            ),
        ]
        if include_chinese_domain
        else []
    )

    all_negatives = neg_eng + neg_cn
    all_cleans = clean_eng + clean_cn
    selected_neg = all_negatives[:max_negatives]
    selected_cln = all_cleans[:max_cleans]
    return selected_neg + selected_cln, para_map, kf_map


def _select_stratified_subset(
    samples: list[PerturbationSample], limit: int
) -> list[PerturbationSample]:
    """按正负平衡（约 50% CLEAN + 50% 分类型错例）做分层抽样。"""
    if limit <= 0 or limit >= len(samples):
        return list(samples)

    clean_pool = [s for s in samples if not s.label_has_error]
    err_pool = [s for s in samples if s.label_has_error]

    if limit >= 2 and clean_pool and err_pool:
        n_clean = min(len(clean_pool), limit // 2)
        n_err = min(len(err_pool), limit - n_clean)
        if n_clean + n_err < limit:
            extra_clean = min(len(clean_pool) - n_clean, limit - n_clean - n_err)
            n_clean += max(0, extra_clean)
            extra_err = min(len(err_pool) - n_err, limit - n_clean - n_err)
            n_err += max(0, extra_err)

        err_buckets: dict[str, list[PerturbationSample]] = {
            k: [] for k in PERTURBATION_TYPES_ORDER if k != "CLEAN"
        }
        for s in err_pool:
            err_buckets.setdefault(s.perturbation_type, []).append(s)

        err_order = [k for k in err_buckets if err_buckets[k]]
        idx_map = {k: 0 for k in err_order}
        selected_err: list[PerturbationSample] = []
        while len(selected_err) < n_err:
            progressed = False
            for k in err_order:
                if len(selected_err) >= n_err:
                    break
                pos = idx_map[k]
                if pos < len(err_buckets[k]):
                    selected_err.append(err_buckets[k][pos])
                    idx_map[k] = pos + 1
                    progressed = True
            if not progressed:
                break

        return selected_err + clean_pool[:n_clean]

    buckets: dict[str, list[PerturbationSample]] = {k: [] for k in PERTURBATION_TYPES_ORDER}
    for s in samples:
        buckets.setdefault(s.perturbation_type, []).append(s)

    order = [k for k in buckets if buckets[k]]
    selected: list[PerturbationSample] = []
    idx_map = {k: 0 for k in order}

    while len(selected) < limit:
        progressed = False
        for k in order:
            if len(selected) >= limit:
                break
            pos = idx_map[k]
            if pos < len(buckets[k]):
                selected.append(buckets[k][pos])
                idx_map[k] = pos + 1
                progressed = True
        if not progressed:
            break
    return selected


def run_perturbation_benchmark(
    mode: Literal["offline", "live", "auto"] = "offline",
    llm_client: Optional[LLMClient] = None,
    model: Optional[str] = None,
    reasoning_effort: Optional[str] = None,
    chapters: Optional[list[ParsedChapter]] = None,
    live_limit: Optional[int] = None,
    allow_fallback: bool = True,
) -> PerturbationBenchmarkReport:
    """运行合成扰动评测集并计算混淆矩阵与分类型检出率。"""
    samples, para_map, kf_map = build_perturbation_dataset(chapters=chapters)
    target_samples = (
        _select_stratified_subset(samples, live_limit)
        if (live_limit is not None and live_limit < len(samples))
        else list(samples)
    )

    resolved_mode = (
        "live"
        if (mode == "live" or (mode == "auto" and llm_client is not None and llm_client.is_configured))
        else "offline"
    )

    items: list[PerturbationEvalItem] = []
    all_usages: list[TokenUsageRecord] = []
    tp = fp = tn = fn = 0
    by_type_counts: dict[str, dict[str, int]] = {}

    for sample in target_samples:
        para = para_map[sample.para_id]
        kf = kf_map.get(sample.fact_id)

        t0 = time.perf_counter()
        has_err, err_span, usages = evaluate_single_sentence(
            candidate_sentence=sample.candidate_sentence,
            source_para=para,
            keyfact=kf,
            mode=resolved_mode,  # type: ignore[arg-type]
            llm_client=llm_client,
            model=model,
            reasoning_effort=reasoning_effort,
            allow_fallback=allow_fallback,
        )
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
        all_usages.extend(usages)

        pred_err = bool(has_err)
        pred_type = err_span.error_type.value if err_span else None
        reason = err_span.reason if err_span else "PASS"
        correct = pred_err == sample.label_has_error

        if sample.label_has_error and pred_err:
            tp += 1
        elif (not sample.label_has_error) and pred_err:
            fp += 1
        elif (not sample.label_has_error) and (not pred_err):
            tn += 1
        else:
            fn += 1

        bucket = by_type_counts.setdefault(
            sample.perturbation_type, {"total": 0, "detected": 0, "correct": 0}
        )
        bucket["total"] += 1
        if pred_err:
            bucket["detected"] += 1
        if correct:
            bucket["correct"] += 1

        items.append(
            PerturbationEvalItem(
                sample=sample,
                predicted_has_error=pred_err,
                predicted_error_type=pred_type,
                reason=reason,
                correct=correct,
                elapsed_ms=elapsed_ms,
            )
        )

    total = len(target_samples)
    positives = tp + fn
    negatives = tn + fp
    accuracy = round((tp + tn) / max(1, total), 4)
    precision = round(tp / (tp + fp), 4) if (tp + fp) > 0 else 0.0
    recall = round(tp / (tp + fn), 4) if (tp + fn) > 0 else 0.0
    f1 = (
        round((2 * precision * recall) / (precision + recall), 4)
        if (precision + recall) > 0
        else 0.0
    )
    fpr = round(fp / (fp + tn), 4) if (fp + tn) > 0 else 0.0

    by_type: dict[str, dict[str, Any]] = {}
    for ptype in PERTURBATION_TYPES_ORDER:
        if ptype not in by_type_counts:
            continue
        c = by_type_counts[ptype]
        tot = max(1, c["total"])
        rate = (
            round(c["correct"] / tot, 4)
            if ptype == "CLEAN"
            else round(c["detected"] / tot, 4)
        )
        by_type[ptype] = {
            "total": c["total"],
            "detected": c["detected"],
            "correct": c["correct"],
            "rate": rate,
        }
    for ptype, c in by_type_counts.items():
        if ptype not in by_type:
            tot = max(1, c["total"])
            by_type[ptype] = {
                "total": c["total"],
                "detected": c["detected"],
                "correct": c["correct"],
                "rate": round(c["detected"] / tot, 4),
            }

    return PerturbationBenchmarkReport(
        mode=resolved_mode,
        total=total,
        positives=positives,
        negatives=negatives,
        tp=tp,
        fp=fp,
        tn=tn,
        fn=fn,
        accuracy=accuracy,
        precision=precision,
        recall=recall,
        f1=f1,
        false_positive_rate=fpr,
        by_type=by_type,
        items=items,
        token_usages=all_usages,
    )


def run_rewrite_diff_showcase(
    mode: Literal["offline", "live", "auto"] = "offline",
    llm_client: Optional[LLMClient] = None,
    model: Optional[str] = None,
    reasoning_effort: Optional[str] = None,
    chapters: Optional[list[ParsedChapter]] = None,
    max_cases: int = 4,
    allow_fallback: bool = True,
) -> list[dict[str, Any]]:
    """
    演示完整 evaluate -> rewrite -> re-evaluate 闭环 Diff（数值/年份/归因 3 类），
    外加 1 个显式达到最大重试上限触发 degrade_failed_blocks 的短引文降级示例，
    并验证同一章内无错 BOOK_CONTENT 块与 EXTERNAL_EXTENSION 块保持字节级未改动。
    """
    samples, para_map, kf_map = build_perturbation_dataset(chapters=chapters)
    resolved_mode = (
        "live"
        if (mode == "live" or (mode == "auto" and llm_client is not None and llm_client.is_configured))
        else "offline"
    )

    def _pick(ptype: str) -> Optional[PerturbationSample]:
        for s in samples:
            if s.perturbation_type == ptype:
                return s
        return None

    clean_candidates = [s for s in samples if s.perturbation_type == "CLEAN"]
    clean_sample: Optional[PerturbationSample] = None
    for cand in clean_candidates:
        ok_err, _, _ = evaluate_single_sentence(
            candidate_sentence=cand.candidate_sentence,
            source_para=para_map[cand.para_id],
            keyfact=kf_map.get(cand.fact_id),
            mode="offline",
        )
        if not ok_err:
            clean_sample = cand
            break
    if clean_sample is None and clean_candidates:
        clean_sample = clean_candidates[0]
    if clean_sample is None:
        return []

    case_specs: list[tuple[str, Optional[PerturbationSample], bool]] = [
        ("case_number_rewrite", _pick("NUMBER_MUTATION"), False),
        ("case_year_rewrite", _pick("YEAR_MUTATION"), False),
        ("case_attribution_rewrite", _pick("ATTRIBUTION_MUTATION"), False),
        ("case_max_retry_degrade", _pick("UNSUPPORTED_EXTRAPOLATION"), True),
    ]
    case_specs = [(cid, smp, deg) for cid, smp, deg in case_specs if smp is not None][:max_cases]

    showcase: list[dict[str, Any]] = []
    for idx, (case_id, sample, is_degrade_demo) in enumerate(case_specs, start=1):
        assert sample is not None
        faulty_para = para_map[sample.para_id]
        clean_para = para_map[clean_sample.para_id]
        faulty_kf = kf_map.get(sample.fact_id) or KeyfactItem(
            fact_id=sample.fact_id,
            section_no=faulty_para.section_no,
            statement=sample.original_sentence,
            para_ids=[faulty_para.para_id],
            quote_snippet=truncate_quote(faulty_para.text, 100),
        )
        clean_kf = kf_map.get(clean_sample.fact_id) or KeyfactItem(
            fact_id=clean_sample.fact_id,
            section_no=clean_para.section_no,
            statement=clean_sample.candidate_sentence,
            para_ids=[clean_para.para_id],
            quote_snippet=truncate_quote(clean_para.text, 100),
        )

        # 使用同一段落集合，确保 clean_kf 与 faulty_kf 无重叠冲突
        case_paras = [faulty_para]
        if clean_para.para_id != faulty_para.para_id:
            case_paras.append(clean_para)
        case_kfs = [faulty_kf]
        if clean_kf.fact_id != faulty_kf.fact_id:
            case_kfs.append(clean_kf)

        faulty_block_id = f"SHOW_{idx:02d}_B01"
        clean_block_id = f"SHOW_{idx:02d}_B02"
        ext_block_id = f"SHOW_{idx:02d}_B03"

        initial_blocks = [
            InterpretationBlock(
                block_id=faulty_block_id,
                chapter_no=faulty_para.chapter_no,
                seq_no=1,
                block_type=BlockType.BOOK_CONTENT,
                content=sample.candidate_sentence,
                cited_para_ids=[faulty_para.para_id],
                short_quotes=[truncate_quote(faulty_para.text, 100)],
                recall_links=[],
                degraded_to_quote=False,
                rewrite_round=0,
            ),
            InterpretationBlock(
                block_id=clean_block_id,
                chapter_no=faulty_para.chapter_no,
                seq_no=2,
                block_type=BlockType.BOOK_CONTENT,
                content=clean_sample.candidate_sentence,
                cited_para_ids=[clean_para.para_id],
                short_quotes=[truncate_quote(clean_para.text, 100)],
                recall_links=[],
                degraded_to_quote=False,
                rewrite_round=0,
            ),
            InterpretationBlock(
                block_id=ext_block_id,
                chapter_no=faulty_para.chapter_no,
                seq_no=3,
                block_type=BlockType.EXTERNAL_EXTENSION,
                content="【书外延伸】从制度演化视角来看，分工程度往往受市场规模与交通条件共同制约。",
                cited_para_ids=[],
                short_quotes=[],
                recall_links=[],
                degraded_to_quote=False,
                rewrite_round=0,
            ),
        ]
        untouched_snapshots = {
            clean_block_id: initial_blocks[1].model_dump(),
            ext_block_id: initial_blocks[2].model_dump(),
        }

        usages: list[TokenUsageRecord] = []
        eval_before, u_eval1 = evaluate_chapter_blocks(
            blocks=initial_blocks,
            keyfacts=case_kfs,
            paragraphs=case_paras,
            mode=resolved_mode,  # type: ignore[arg-type]
            llm_client=llm_client,
            model=model,
            reasoning_effort=reasoning_effort,
            allow_fallback=allow_fallback,
        )
        usages.extend(u_eval1)

        diffs: list[BlockDiffRecord] = []
        if is_degrade_demo:
            updated_blocks, diffs, _degraded_ids = degrade_failed_blocks(
                blocks=initial_blocks,
                eval_report=eval_before,
                keyfacts=case_kfs,
                paragraphs=case_paras,
                round_no=2,
            )
        else:
            updated_blocks, diffs, u_rw = rewrite_chapter_blocks(
                blocks=initial_blocks,
                eval_report=eval_before,
                keyfacts=case_kfs,
                paragraphs=case_paras,
                round_no=1,
                mode=resolved_mode,  # type: ignore[arg-type]
                llm_client=llm_client,
                model=model,
                reasoning_effort=reasoning_effort,
                allow_fallback=allow_fallback,
            )
            usages.extend(u_rw)

        eval_after, u_eval2 = evaluate_chapter_blocks(
            blocks=updated_blocks,
            keyfacts=case_kfs,
            paragraphs=case_paras,
            mode=resolved_mode,  # type: ignore[arg-type]
            llm_client=llm_client,
            model=model,
            reasoning_effort=reasoning_effort,
            allow_fallback=allow_fallback,
        )
        usages.extend(u_eval2)

        updated_map = {b.block_id: b for b in updated_blocks}
        untouched_preserved = (
            updated_map[clean_block_id].model_dump() == untouched_snapshots[clean_block_id]
            and updated_map[ext_block_id].model_dump() == untouched_snapshots[ext_block_id]
        )

        target_diff = next((d for d in diffs if d.block_id == faulty_block_id), None)
        target_block_after = updated_map[faulty_block_id]

        showcase.append(
            {
                "case_id": case_id,
                "perturbation_type": sample.perturbation_type,
                "para_id": sample.para_id,
                "is_degradation_demo": is_degrade_demo,
                "before_content": initial_blocks[0].content,
                "after_content": target_block_after.content,
                "unified_diff": target_diff.unified_diff if target_diff else "",
                "degraded_to_quote": target_block_after.degraded_to_quote,
                "short_quotes": target_block_after.short_quotes,
                "untouched_preserved": untouched_preserved,
                "before_eval": {
                    "faithfulness_score": eval_before.faithfulness_score,
                    "completeness_score": eval_before.completeness_score,
                    "error_count": len(eval_before.error_spans),
                    "need_rewrite": eval_before.need_rewrite,
                },
                "after_eval": {
                    "faithfulness_score": eval_after.faithfulness_score,
                    "completeness_score": eval_after.completeness_score,
                    "error_count": len(eval_after.error_spans),
                    "need_rewrite": eval_after.need_rewrite,
                },
                "token_usages": [u.model_dump() for u in usages],
            }
        )

    return showcase


def render_perturbation_markdown(
    report: PerturbationBenchmarkReport,
    diffs: list[dict[str, Any]],
) -> str:
    """将合成扰动评测报告与 Diff 演示渲染为结构化 Markdown。"""
    lines = [
        f"# 合成扰动评测与定点重写 Diff 报告 (`mode={report.mode}`)",
        "",
        "## 1. 总体混淆矩阵与评测指标",
        "| 样本总数 | 实际含错 (Pos) | 实际无错 (Neg) | TP | FP | TN | FN | Accuracy | Precision | Recall | F1 | FPR |",
        "| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        (
            f"| {report.total} | {report.positives} | {report.negatives} | "
            f"{report.tp} | {report.fp} | {report.tn} | {report.fn} | "
            f"{report.accuracy:.4f} | {report.precision:.4f} | {report.recall:.4f} | "
            f"{report.f1:.4f} | {report.false_positive_rate:.4f} |"
        ),
        "",
        "## 2. 按扰动类型分组统计",
        "| 扰动类型 | 样本数 | 判错数 (Detected) | 判定正确数 | 指标率 (检出率 / CLEAN通过率) |",
        "| :--- | ---: | ---: | ---: | ---: |",
    ]
    for ptype, stat in report.by_type.items():
        lines.append(
            f"| `{ptype}` | {stat['total']} | {stat['detected']} | {stat['correct']} | {stat['rate']:.4f} |"
        )

    lines.extend(
        [
            "",
            "## 3. 样本评测抽检明细",
            "| 样本 ID | 来源 | 扰动类型 | 真值含错 | 预测含错 | 预测错型 | 判定正确 | 耗时 (ms) |",
            "| :--- | :--- | :--- | :---: | :---: | :--- | :---: | ---: |",
        ]
    )
    for item in report.items:
        s = item.sample
        lines.append(
            f"| `{s.sample_id}` | `{s.source_type}` | `{s.perturbation_type}` | "
            f"{s.label_has_error} | {item.predicted_has_error} | "
            f"`{item.predicted_error_type or '-'}` | {item.correct} | {item.elapsed_ms:.2f} |"
        )

    lines.extend(["", "## 4. 定点重写 Before/After Diff 与超限降级演示"])
    for d in diffs:
        be = d["before_eval"]
        ae = d["after_eval"]
        lines.extend(
            [
                f"### `{d['case_id']}`（`{d['perturbation_type']}` | `para_id={d['para_id']}` | `degraded_to_quote={d['degraded_to_quote']}` | `untouched_preserved={d['untouched_preserved']}`）",
                (
                    f"- 重写前：`faithfulness={be['faithfulness_score']:.4f}`, `error_count={be['error_count']}` "
                    f"-> 重写后：`faithfulness={ae['faithfulness_score']:.4f}`, `error_count={ae['error_count']}`"
                ),
                "```diff",
                d["unified_diff"] or "(no diff)",
                "```",
            ]
        )
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description="运行阶段二合成扰动负样本评测与 Diff 演示")
    ap.add_argument("--mode", default="offline", choices=["offline", "live", "auto"])
    ap.add_argument("--live-limit", type=int, default=None, help="分层抽样条数限制（live 模式推荐 8）")
    ap.add_argument("--no-fallback", action="store_true", help="禁用备选模型自动降级")
    ap.add_argument(
        "--out-md",
        default=str(BASE_DIR / "data" / "perturbation_benchmark.md"),
    )
    ap.add_argument(
        "--out-json",
        default=str(BASE_DIR / "data" / "perturbation_benchmark.json"),
    )
    args = ap.parse_args()

    settings = get_settings()
    allow_fallback = not args.no_fallback
    llm_client = LLMClient(
        api_key=settings.llm_api_key,
        base_url=settings.llm_base_url,
        default_model=settings.llm_eval_model,
        reasoning_effort=settings.resolve_reasoning_effort("eval"),
        max_tokens=settings.llm_max_tokens,
        use_stream=settings.llm_use_stream,
        connect_timeout_sec=settings.llm_connect_timeout_sec,
        read_timeout_sec=settings.llm_read_timeout_sec,
        max_stream_sec=settings.llm_max_stream_sec,
        max_retries=settings.llm_max_retries,
        min_interval_sec=settings.llm_min_interval_sec,
        fallback_models=settings.parsed_fallback_models() if allow_fallback else [],
    )

    report = run_perturbation_benchmark(
        mode=args.mode,
        llm_client=llm_client,
        model=settings.llm_eval_model,
        reasoning_effort=settings.resolve_reasoning_effort("eval"),
        live_limit=args.live_limit,
        allow_fallback=allow_fallback,
    )
    diffs = run_rewrite_diff_showcase(
        mode=args.mode,
        llm_client=llm_client,
        model=settings.llm_eval_model,
        reasoning_effort=settings.resolve_reasoning_effort("eval"),
        allow_fallback=allow_fallback,
    )
    md_text = render_perturbation_markdown(report, diffs)

    out_md = Path(args.out_md)
    out_json = Path(args.out_json)
    out_md.parent.mkdir(parents=True, exist_ok=True)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_md.write_text(md_text, encoding="utf-8")
    out_json.write_text(
        json.dumps(
            {"report": report.model_dump(), "diffs": diffs},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(
        json.dumps(
            {
                "mode": report.mode,
                "total": report.total,
                "tp": report.tp,
                "fp": report.fp,
                "tn": report.tn,
                "fn": report.fn,
                "precision": report.precision,
                "recall": report.recall,
                "f1": report.f1,
                "false_positive_rate": report.false_positive_rate,
                "out_md": str(out_md),
                "out_json": str(out_json),
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
