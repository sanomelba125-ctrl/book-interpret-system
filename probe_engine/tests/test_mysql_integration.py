# -*- coding: utf-8 -*-
"""MySQL 8.0 实库集成测试：utf8mb4/LONGTEXT/JSON、全 8 表幂等 UPSERT 与单章离线编译闭环。"""
import os
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.config import BASE_DIR, ProbeSettings, get_service_settings
from core.db import (
    BlockRewriteDiffORM,
    BookChapterORM,
    BookConceptORM,
    BookORM,
    BookParagraphORM,
    ChapterCompileTaskORM,
    CompileJobORM,
    CritiqueCardORM,
    InterpretationBlockORM,
    build_engine,
    count_completed_chapter_tasks,
    fail_stale_running_jobs,
    get_book,
    get_book_chapters,
    get_chapter_block_diffs,
    get_chapter_blocks,
    get_chapter_critique_cards,
    get_chapter_task,
    get_compile_job,
    get_task_owner_book_id,
    init_db,
    list_book_compile_jobs,
    list_book_concepts,
    patch_chapter_task,
    patch_compile_job,
    replace_book_concepts,
    replace_chapter_block_diffs,
    replace_chapter_blocks,
    replace_chapter_critique_cards,
    upsert_book,
    upsert_book_chapters,
    upsert_chapter_task,
    upsert_compile_job,
    upsert_paragraphs,
    utc_now,
)
from core.schemas import (
    ArgumentSkeleton,
    BlockDiffRecord,
    BlockType,
    CopyrightPolicy,
    CritiqueCard,
    EvidenceItem,
    GCEMBEntry,
    InterpretationBlock,
    ParagraphNode,
    RecallLink,
    VerdictType,
)
from pipeline.graph_book import run_book_compilation
from pipeline.parser import ParsedBook, ParsedChapter, ingest_book_to_db, parse_book


def _resolve_mysql_test_url() -> str:
    env_url = os.environ.get("MYSQL_TEST_URL", "").strip()
    if env_url:
        return env_url
    return (get_service_settings().mysql_test_url or "").strip()


def _cleanup_prefix(engine, book_id: str, task_id: str) -> None:
    with Session(engine) as session:
        session.execute(delete(BookConceptORM).where(BookConceptORM.task_id == task_id))
        session.execute(delete(BlockRewriteDiffORM).where(BlockRewriteDiffORM.task_id == task_id))
        session.execute(delete(CritiqueCardORM).where(CritiqueCardORM.task_id == task_id))
        session.execute(delete(InterpretationBlockORM).where(InterpretationBlockORM.task_id == task_id))
        session.execute(delete(ChapterCompileTaskORM).where(ChapterCompileTaskORM.task_id == task_id))
        session.execute(delete(CompileJobORM).where(CompileJobORM.task_id == task_id))
        session.execute(delete(BookChapterORM).where(BookChapterORM.book_id == book_id))
        session.execute(delete(BookParagraphORM).where(BookParagraphORM.book_id == book_id))
        session.execute(delete(BookORM).where(BookORM.book_id == book_id))
        session.commit()


@pytest.fixture(scope="module")
def mysql_engine():
    url = _resolve_mysql_test_url()
    if not url:
        pytest.skip("MYSQL_TEST_URL 未配置，跳过 MySQL 8.0 集成测试")
    engine = build_engine(url)
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except OperationalError as exc:
        engine.dispose()
        pytest.skip(f"MySQL 8.0 不可用 ({type(exc).__name__})，跳过集成测试")
    init_db(engine)
    try:
        yield engine
    finally:
        engine.dispose()


def test_mysql8_charset_longtext_json_and_8table_idempotency(mysql_engine) -> None:
    uid = uuid.uuid4().hex[:8]
    book_id = f"it_bk_{uid}"
    task_id = f"it_task_{uid}"
    long_zh = ("亚当·斯密分工理论长文本测试—中文特殊标点《国富论》•①②。" * 2500)
    assert len(long_zh) > 70_000

    try:
        with mysql_engine.connect() as conn:
            charset = conn.execute(text("SELECT @@character_set_database")).scalar_one()
            tz_global, tz_session = conn.execute(
                text("SELECT @@global.time_zone, @@session.time_zone")
            ).one()
        assert str(charset).lower() == "utf8mb4"
        assert tz_global == "+00:00"
        assert tz_session == "+00:00"

        # 验证 MySQL 8.0.20+ 上 SQLAlchemy 自动使用 row alias 而非废弃 VALUES()
        assert mysql_engine.dialect._requires_alias_for_on_duplicate_key is True

        # 1. books
        upsert_book(
            mysql_engine,
            book_id=book_id,
            title="国富论测试版",
            author="亚当·斯密",
            copyright_policy=CopyrightPolicy.PUBLIC_DOMAIN,
            source_path="/virtual/wn.epub",
            total_chapters=2,
        )
        upsert_book(
            mysql_engine,
            book_id=book_id,
            title="国富论（更新）",
            author="亚当·斯密",
            copyright_policy=CopyrightPolicy.RESTRICTED_SANDBOX,
            source_path="/virtual/wn.epub",
            total_chapters=3,
        )
        # preserve_existing_metadata=True 不得覆盖已降级版权策略与书名
        upsert_book(
            mysql_engine,
            book_id=book_id,
            title="不应覆盖的标题",
            author="不应覆盖的作者",
            copyright_policy=CopyrightPolicy.PUBLIC_DOMAIN,
            source_path="/virtual/evil.epub",
            total_chapters=4,
            preserve_existing_metadata=True,
        )
        bk = get_book(mysql_engine, book_id)
        assert bk is not None
        assert bk["title"] == "国富论（更新）"
        assert bk["copyright_policy"] == CopyrightPolicy.RESTRICTED_SANDBOX.value
        assert bk["source_path"] == "/virtual/wn.epub"
        assert bk["total_chapters"] == 4

        # 同连接检查 SHOW WARNINGS，确认 UPSERT 零 VALUES() 废弃告警
        from core.db import _dialect_upsert

        with Session(mysql_engine) as warn_sess:
            _dialect_upsert(
                warn_sess,
                BookORM.__table__,
                [
                    {
                        "book_id": book_id,
                        "title": "国富论（更新）",
                        "author": "亚当·斯密",
                        "copyright_policy": CopyrightPolicy.RESTRICTED_SANDBOX.value,
                        "source_path": "/virtual/wn.epub",
                        "total_chapters": 4,
                        "created_at": utc_now(),
                    }
                ],
                conflict_cols=["book_id"],
                update_cols=["total_chapters"],
            )
            warnings = warn_sess.execute(text("SHOW WARNINGS")).all()
            warn_sess.commit()
        assert not warnings, f"Unexpected MySQL warnings on upsert: {warnings}"

        # 2. book_paragraphs (LONGTEXT > 64KB + utf8mb4)
        para = ParagraphNode(
            book_id=book_id,
            chapter_no=1,
            section_no=1,
            para_id=f"P{uid}_0001",
            text=long_zh,
            char_len=len(long_zh),
        )
        upsert_paragraphs(mysql_engine, [para])
        upsert_paragraphs(mysql_engine, [para])

        # 3. book_chapters
        parsed_meta = ParsedBook(
            book_id=book_id,
            title="国富论（更新）",
            author="亚当·斯密",
            source_path="/virtual/wn.epub",
            chapters=[
                ParsedChapter(
                    chapter_no=1,
                    chapter_title="第一章：论分工",
                    raw_text=long_zh[:200],
                    paragraphs=[para],
                )
            ],
        )
        upsert_book_chapters(mysql_engine, parsed_meta)
        upsert_book_chapters(mysql_engine, parsed_meta)
        chaps = get_book_chapters(mysql_engine, book_id)
        assert len(chaps) == 1
        assert chaps[0]["chapter_title"] == "第一章：论分工"
        assert chaps[0]["para_count"] == 1
        assert chaps[0]["char_count"] == len(long_zh)

        # 4. compile_jobs
        upsert_compile_job(
            mysql_engine,
            task_id=task_id,
            book_id=book_id,
            job_type="BOOK_COMPILE",
            target_chapters=[1],
            status="QUEUED",
            mode="offline",
            enable_track2=True,
            agg_prompt_version="agg-v1",
            total_chapters=1,
        )
        upsert_compile_job(
            mysql_engine,
            task_id=task_id,
            book_id=book_id,
            job_type="BOOK_COMPILE",
            target_chapters=[1],
            status="RUNNING",
            mode="offline",
            enable_track2=True,
            agg_prompt_version="agg-v1",
            total_chapters=1,
        )
        assert patch_compile_job(
            mysql_engine,
            task_id,
            status="COMPLETED",
            completed_chapters=1,
            finished_at=utc_now(),
        )
        job = get_compile_job(mysql_engine, task_id)
        assert job is not None and job["status"] == "COMPLETED"
        assert job["target_chapters"] == [1]
        assert len(list_book_compile_jobs(mysql_engine, book_id)) == 1

        # 5. chapter_compile_tasks (JSON roundtrip)
        usage_payload = [{"stage": "gen", "model": "deepseek-flash", "prompt_tokens": 123, "completion_tokens": 45}]
        upsert_chapter_task(
            mysql_engine,
            task_id=task_id,
            book_id=book_id,
            chapter_no=1,
            status="PARSED",
            key_parse="a" * 64,
        )
        patch_chapter_task(
            mysql_engine,
            task_id,
            book_id,
            1,
            status="COMPLETED",
            key_gen="b" * 64,
            key_eval="c" * 64,
            key_agg="d" * 64,
            token_usage_json=usage_payload,
            elapsed_ms=2500,
        )
        ctask = get_chapter_task(mysql_engine, task_id, 1)
        assert ctask is not None and ctask["key_parse"] == "a" * 64
        assert ctask["token_usage_json"] == usage_payload
        assert count_completed_chapter_tasks(mysql_engine, task_id) == 1
        assert get_task_owner_book_id(mysql_engine, task_id) == book_id

        # 验证 fail_stale_running_jobs 仅收敛本测试预置的 RUNNING 任务
        assert patch_compile_job(mysql_engine, task_id, status="RUNNING", finished_at=None)
        reconciled = fail_stale_running_jobs(mysql_engine, reason="test restart")
        assert reconciled >= 1
        after_fail = get_compile_job(mysql_engine, task_id)
        assert after_fail is not None and after_fail["status"] == "FAILED"
        assert after_fail["error_message"] == "test restart"

        # 6. interpretation_blocks (LONGTEXT + JSON)
        blk = InterpretationBlock(
            block_id=f"B{uid}_C01_B01",
            chapter_no=1,
            seq_no=1,
            block_type=BlockType.BOOK_CONTENT,
            content=long_zh,
            cited_para_ids=[para.para_id],
            short_quotes=["亚当·斯密提出分工提高劳动生产率。"],
            recall_links=[
                RecallLink(
                    anchor_text="分工",
                    target_chapter_no=1,
                    target_para_id=para.para_id,
                    reason="核心概念首现",
                )
            ],
        )
        replace_chapter_blocks(mysql_engine, task_id, book_id, 1, [blk])
        replace_chapter_blocks(mysql_engine, task_id, book_id, 1, [blk])
        loaded_blocks = get_chapter_blocks(mysql_engine, task_id, 1)
        assert len(loaded_blocks) == 1
        assert len(loaded_blocks[0].content) == len(long_zh)
        assert loaded_blocks[0].recall_links[0].anchor_text == "分工"

        # 7. critique_cards (JSON)
        card = CritiqueCard(
            card_id=f"C{uid}_C01_V01",
            chapter_no=1,
            claim_text="分工提升制针厂劳动生产率。",
            argument_skeleton=ArgumentSkeleton(
                premise="18 道工序拆分", evidence_type="案例", conclusion="产量成倍提高"
            ),
            verdict=VerdictType.SUPPORTED,
            reasoning="与外部经济学条目一致，证据充分。",
            evidences=[
                EvidenceItem(
                    evidence_id="E1",
                    source="wikipedia_en",
                    title="Division of labour",
                    url="https://en.wikipedia.org/wiki/Division_of_labour",
                    snippet="Pin factory example",
                    relevance_score=0.91,
                )
            ],
        )
        replace_chapter_critique_cards(mysql_engine, task_id, book_id, 1, [card])
        replace_chapter_critique_cards(mysql_engine, task_id, book_id, 1, [card])
        loaded_cards = get_chapter_critique_cards(mysql_engine, task_id, 1)
        assert len(loaded_cards) == 1 and loaded_cards[0].verdict == VerdictType.SUPPORTED

        # 8. block_rewrite_diffs (LONGTEXT + JSON)
        diff_rec = BlockDiffRecord(
            round_no=1,
            block_id=blk.block_id,
            before_content=long_zh,
            after_content="纠偏后的精读内容。",
            unified_diff="--- before\n+++ after\n-old\n+new\n",
            targeted_error_types=["UNSUPPORTED_EXTRAPOLATION"],
            added_fact_ids=["F01"],
            degraded_to_quote=False,
            changed=True,
        )
        replace_chapter_block_diffs(mysql_engine, task_id, book_id, 1, [diff_rec])
        replace_chapter_block_diffs(mysql_engine, task_id, book_id, 1, [diff_rec])
        loaded_diffs = get_chapter_block_diffs(mysql_engine, task_id, 1)
        assert len(loaded_diffs) == 1
        assert len(loaded_diffs[0]["before_content"]) == len(long_zh)
        assert loaded_diffs[0]["targeted_error_types"] == ["UNSUPPORTED_EXTRAPOLATION"]

        # 9. book_concepts (GCEMB 大小写无关去重 + <= 80 上限 + 幂等替换)
        concept_entries = [
            GCEMBEntry(
                concept="Division of Labor",
                aliases=["劳动分工", "分工"],
                first_chapter_no=1,
                first_para_id="c1_s1_p1",
                brief_def="按工序专业化提升劳动效率",
            ),
            GCEMBEntry(
                concept="division of labor",
                aliases=["重复大小写变体"],
                first_chapter_no=2,
                first_para_id="c2_s1_p1",
                brief_def="应被大小写无关去重忽略",
            ),
        ] + [
            GCEMBEntry(
                concept=f"Concept_{i:03d}",
                aliases=[f"概念{i}"],
                first_chapter_no=1 + (i % 3),
                first_para_id=f"c{1 + (i % 3)}_s1_p1",
                brief_def=f"第 {i} 号概念定义",
            )
            for i in range(95)
        ]
        saved_count = replace_book_concepts(mysql_engine, task_id, book_id, concept_entries)
        assert saved_count == 80
        saved_count_2 = replace_book_concepts(mysql_engine, task_id, book_id, concept_entries)
        assert saved_count_2 == 80
        loaded_concepts = list_book_concepts(mysql_engine, book_id, task_id)
        assert len(loaded_concepts) == 80
        assert any(c["concept"] == "Division of Labor" for c in loaded_concepts)
        assert loaded_concepts[0]["first_chapter_no"] == 1

        # 验证 9 表均严格无重复行
        with Session(mysql_engine) as session:
            assert session.scalar(select(func.count(BookORM.id)).where(BookORM.book_id == book_id)) == 1
            assert session.scalar(select(func.count(BookParagraphORM.id)).where(BookParagraphORM.book_id == book_id)) == 1
            assert session.scalar(select(func.count(BookChapterORM.id)).where(BookChapterORM.book_id == book_id)) == 1
            assert session.scalar(select(func.count(CompileJobORM.id)).where(CompileJobORM.task_id == task_id)) == 1
            assert session.scalar(select(func.count(ChapterCompileTaskORM.id)).where(ChapterCompileTaskORM.task_id == task_id)) == 1
            assert session.scalar(select(func.count(InterpretationBlockORM.id)).where(InterpretationBlockORM.task_id == task_id)) == 1
            assert session.scalar(select(func.count(CritiqueCardORM.id)).where(CritiqueCardORM.task_id == task_id)) == 1
            assert session.scalar(select(func.count(BlockRewriteDiffORM.id)).where(BlockRewriteDiffORM.task_id == task_id)) == 1
            assert session.scalar(select(func.count(BookConceptORM.id)).where(BookConceptORM.task_id == task_id)) == 80
    finally:
        _cleanup_prefix(mysql_engine, book_id, task_id)


def test_mysql8_offline_single_chapter_compile_and_cache_hit(mysql_engine, tmp_path: Path) -> None:
    wn_epub = BASE_DIR / "corpus" / "wealth_of_nations.epub"
    if not wn_epub.exists():
        pytest.skip("wealth_of_nations.epub 不存在，跳过编译集成测试")

    uid = uuid.uuid4().hex[:8]
    book_id = f"it_wn_{uid}"
    task_id = f"it_wn_task_{uid}"
    gcemb_file = tmp_path / f"gcemb_{task_id}.json"
    settings = ProbeSettings()

    try:
        parsed = parse_book(wn_epub, book_id=book_id)
        ingest_book_to_db(
            engine=mysql_engine,
            parsed_book=parsed,
            task_id=task_id,
            parser_version=settings.parser_version,
            copyright_policy=CopyrightPolicy.PUBLIC_DOMAIN,
            chapters_filter={1},
        )
        res1 = run_book_compilation(
            parsed_book=parsed,
            engine=mysql_engine,
            settings=settings,
            task_id=task_id,
            copyright_policy=CopyrightPolicy.PUBLIC_DOMAIN,
            chapters_filter={1},
            mode="offline",
            gcemb_path=gcemb_file,
            enable_track2=True,
            critic_mode="offline",
        )
        assert res1["chapters"][0]["status"] in ("COMPLETED", "COMPLETED_DEGRADED")
        assert len(get_book_chapters(mysql_engine, book_id)) >= 1
        assert len(get_chapter_blocks(mysql_engine, task_id, 1)) >= 2

        res2 = run_book_compilation(
            parsed_book=parsed,
            engine=mysql_engine,
            settings=settings,
            task_id=task_id,
            copyright_policy=CopyrightPolicy.PUBLIC_DOMAIN,
            chapters_filter={1},
            mode="offline",
            gcemb_path=gcemb_file,
            enable_track2=True,
            critic_mode="offline",
        )
        assert res2["chapters"][0]["status"] == "COMPLETED_CACHED"
    finally:
        _cleanup_prefix(mysql_engine, book_id, task_id)
