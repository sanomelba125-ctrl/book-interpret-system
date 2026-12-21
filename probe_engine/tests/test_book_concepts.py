# -*- coding: utf-8 -*-
"""GCEMB 书级概念词典持久化与单章刷新保留测试（SQLite）。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.config import ProbeSettings
from core.db import (
    build_engine,
    init_db,
    list_book_concepts,
    replace_book_concepts,
)
from core.schemas import CopyrightPolicy, GCEMBEntry, ParagraphNode
from pipeline.graph_book import load_gcemb_store, run_book_compilation, save_gcemb_store
from pipeline.parser import ParsedBook, ParsedChapter


def test_replace_book_concepts_dedup_cap_and_replace(tmp_path: Path) -> None:
    engine = build_engine(f"sqlite:///{(tmp_path / 'concepts.db').as_posix()}")
    init_db(engine)
    try:
        entries = [
            GCEMBEntry(
                concept="  ",
                aliases=[],
                first_chapter_no=1,
                first_para_id="c1_s1_p1",
                brief_def="应被跳过",
            ),
            GCEMBEntry(
                concept="Pin Factory",
                aliases=["制针工厂"],
                first_chapter_no=1,
                first_para_id="c1_s1_p1",
                brief_def="分工经典案例",
            ),
            GCEMBEntry(
                concept="pin factory",
                aliases=["重复"],
                first_chapter_no=2,
                first_para_id="c2_s1_p1",
                brief_def="大小写重复应丢弃",
            ),
        ] + [
            GCEMBEntry(
                concept=f"Term {i}",
                aliases=[f"术语{i}"],
                first_chapter_no=1,
                first_para_id="c1_s1_p1",
                brief_def=f"定义{i}",
            )
            for i in range(90)
        ]

        count = replace_book_concepts(engine, "t1", "b1", entries)
        assert count == 80
        rows = list_book_concepts(engine, "b1")
        assert len(rows) == 80
        assert rows[0]["concept"] == "Pin Factory"
        assert rows[0]["aliases"] == ["制针工厂"]

        # 幂等替换：仅保留新集合
        new_count = replace_book_concepts(
            engine,
            "t1",
            "b1",
            [
                GCEMBEntry(
                    concept="Market Size",
                    aliases=["市场规模"],
                    first_chapter_no=3,
                    first_para_id="c3_s1_p1",
                    brief_def="分工受市场范围限制",
                )
            ],
        )
        assert new_count == 1
        rows2 = list_book_concepts(engine, "b1", "t1")
        assert [r["concept"] for r in rows2] == ["Market Size"]
    finally:
        engine.dispose()


def test_ch1_refresh_preserves_ch2_concepts_in_db(tmp_path: Path) -> None:
    engine = build_engine(f"sqlite:///{(tmp_path / 'refresh_concepts.db').as_posix()}")
    init_db(engine)
    gcemb_path = tmp_path / "gcemb_t_ref.json"
    settings = ProbeSettings()

    ch1_text = (
        "The greatest improvement in the productive powers of labour seems "
        "to have been the effects of the division of labour in a pin factory."
    )
    ch2_text = (
        "The propensity to truck, barter, and exchange one thing for another "
        "is common to all men in commercial society."
    )
    ch1 = ParsedChapter(
        chapter_no=1,
        chapter_title="Chapter 1: Division of Labor",
        raw_text=ch1_text,
        paragraphs=[
            ParagraphNode(
                book_id="b_ref",
                chapter_no=1,
                section_no=1,
                para_id="c1_s1_p1",
                text=ch1_text,
                char_len=len(ch1_text),
            )
        ],
    )
    ch2 = ParsedChapter(
        chapter_no=2,
        chapter_title="Chapter 2: Principle of Exchange",
        raw_text=ch2_text,
        paragraphs=[
            ParagraphNode(
                book_id="b_ref",
                chapter_no=2,
                section_no=1,
                para_id="c2_s1_p1",
                text=ch2_text,
                char_len=len(ch2_text),
            )
        ],
    )
    book = ParsedBook(
        book_id="b_ref",
        title="Wealth Test",
        author="Adam Smith",
        source_path="virtual://wealth_test.txt",
        chapters=[ch1, ch2],
    )

    try:
        run_book_compilation(
            parsed_book=book,
            engine=engine,
            settings=settings,
            task_id="t_ref",
            copyright_policy=CopyrightPolicy.PUBLIC_DOMAIN,
            mode="offline",
            gcemb_path=gcemb_path,
            enable_track2=False,
        )
        # 注入一条第 2 章独有概念并模拟仅刷新第 1 章
        store = load_gcemb_store(gcemb_path)
        ch2_sentinel = GCEMBEntry(
            concept="Barter Sentinel Ch2",
            aliases=["易货哨兵"],
            first_chapter_no=2,
            first_para_id="c2_s1_p1",
            brief_def="第2章专有概念，刷新第1章时不得丢失",
        )
        store.setdefault(2, []).append(ch2_sentinel)
        save_gcemb_store(gcemb_path, store)

        run_book_compilation(
            parsed_book=book,
            engine=engine,
            settings=settings,
            task_id="t_ref",
            copyright_policy=CopyrightPolicy.PUBLIC_DOMAIN,
            chapters_filter={1},
            mode="offline",
            force_recompute=True,
            gcemb_path=gcemb_path,
            enable_track2=False,
        )

        concepts = list_book_concepts(engine, "b_ref", "t_ref")
        names = {c["concept"] for c in concepts}
        assert "Barter Sentinel Ch2" in names
        assert any(c["first_chapter_no"] == 1 for c in concepts)
        assert len(concepts) <= 80
    finally:
        engine.dispose()
