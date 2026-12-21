# -*- coding: utf-8 -*-
"""Day 1 探针底座单元测试：数据契约、四级哈希级联、数据库幂等写入。"""
import sys
from pathlib import Path
from sqlalchemy import func, select
from sqlalchemy.orm import Session

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.config import estimate_token_cost_cny
from core.db import (
    ChapterCompileTaskORM,
    CritiqueCardORM,
    InterpretationBlockORM,
    build_engine,
    get_chapter_task,
    init_db,
    replace_chapter_blocks,
    replace_chapter_critique_cards,
    upsert_book,
    upsert_chapter_task,
    upsert_paragraphs,
)
from core.hash_cache import build_chapter_hash_bundle, decide_resume_stage
from core.schemas import (
    ArgumentSkeleton,
    BlockType,
    CopyrightPolicy,
    CritiqueCard,
    EvidenceItem,
    InterpretationBlock,
    KeyfactItem,
    ParagraphNode,
    RecallLink,
    VerdictType,
)


def test_short_quote_truncation_and_critique_guardrail() -> None:
    long_text = "这是一段超过一百个字的原文引文" * 10
    kf = KeyfactItem(
        fact_id="f1",
        section_no=1,
        statement="亚当斯密提出分工提高劳动生产率。",
        para_ids=["c1_s1_p1"],
        quote_snippet=long_text,
    )
    assert len(kf.quote_snippet) <= 100
    assert kf.quote_snippet.endswith("…")

    # 无权威证据时禁止判伪，必须自动降级为 INSUFFICIENT
    card_no_ev = CritiqueCard(
        card_id="card_1",
        chapter_no=1,
        claim_text="某年份某事件结论",
        argument_skeleton=ArgumentSkeleton(
            premise="前提", evidence_type="统计", conclusion="结论"
        ),
        verdict=VerdictType.REFUTED,
        reasoning="模型主观判断有误",
        evidences=[],
    )
    assert card_no_ev.verdict == VerdictType.INSUFFICIENT
    assert "自动降级" in card_no_ev.reasoning

    # 有真实证据时允许判伪
    card_with_ev = CritiqueCard(
        card_id="card_2",
        chapter_no=1,
        claim_text="某年份某事件结论",
        argument_skeleton=ArgumentSkeleton(
            premise="前提", evidence_type="百科", conclusion="结论"
        ),
        verdict=VerdictType.REFUTED,
        reasoning="与史实冲突",
        evidences=[
            EvidenceItem(
                evidence_id="E1",
                source="wikipedia",
                title="Example",
                url="https://en.wikipedia.org/wiki/Example",
                snippet="Fact snippet",
                relevance_score=0.92,
            )
        ],
    )
    assert card_with_ev.verdict == VerdictType.REFUTED


def test_four_level_hash_cascade_and_resume() -> None:
    base = build_chapter_hash_bundle(
        chapter_raw_text="第一章原文内容",
        parser_version="parse-v1",
        gcemb_snapshot=[{"concept": "分工", "first_chapter_no": 1}],
        gen_prompt_version="gen-v1",
        gen_model="deepseek-flash",
        eval_prompt_version="eval-v1",
        eval_model="deepseek-flash",
        agg_prompt_version="agg-v1",
    )
    assert decide_resume_stage(None, base) == "RUN_PARSE"

    stored_all = base.model_dump()
    assert decide_resume_stage(stored_all, base) == "SKIP_ALL"

    # 仅改评估 Prompt 版本：parse 和 gen 保留命中，精确从 RUN_EVAL 重算
    eval_changed = build_chapter_hash_bundle(
        chapter_raw_text="第一章原文内容",
        parser_version="parse-v1",
        gcemb_snapshot=[{"concept": "分工", "first_chapter_no": 1}],
        gen_prompt_version="gen-v1",
        gen_model="deepseek-flash",
        eval_prompt_version="eval-v2",
        eval_model="deepseek-flash",
        agg_prompt_version="agg-v1",
    )
    assert eval_changed.key_parse == base.key_parse
    assert eval_changed.key_gen == base.key_gen
    assert eval_changed.key_eval != base.key_eval
    assert eval_changed.key_agg != base.key_agg
    assert decide_resume_stage(stored_all, eval_changed) == "RUN_EVAL"


def test_db_idempotency_and_cost_estimation(tmp_path: Path) -> None:
    db_path = tmp_path / "probe_test.db"
    engine = build_engine(f"sqlite:///{db_path.as_posix()}")
    init_db(engine)

    upsert_book(
        engine,
        book_id="wealth_of_nations",
        title="国富论",
        author="Adam Smith",
        copyright_policy=CopyrightPolicy.PUBLIC_DOMAIN,
        total_chapters=5,
    )
    upsert_paragraphs(
        engine,
        [
            ParagraphNode(
                book_id="wealth_of_nations",
                chapter_no=1,
                section_no=1,
                para_id="c1_s1_p1",
                text="劳动生产力上最大的增进，似乎都是分工的结果。",
                char_len=0,
            )
        ],
    )

    bundle = build_chapter_hash_bundle(
        chapter_raw_text="劳动生产力上最大的增进",
        parser_version="parse-v1",
        gcemb_snapshot=[],
        gen_prompt_version="gen-v1",
        gen_model="deepseek-flash",
        eval_prompt_version="eval-v1",
        eval_model="deepseek-flash",
        agg_prompt_version="agg-v1",
    )
    # 重复写入同一 (task_id, chapter_no) 两次，确认无重复行且状态更新
    upsert_chapter_task(
        engine,
        task_id="task_001",
        book_id="wealth_of_nations",
        chapter_no=1,
        status="RUNNING",
        key_parse=bundle.key_parse,
    )
    upsert_chapter_task(
        engine,
        task_id="task_001",
        book_id="wealth_of_nations",
        chapter_no=1,
        status="COMPLETED",
        key_parse=bundle.key_parse,
        key_gen=bundle.key_gen,
        key_eval=bundle.key_eval,
        key_agg=bundle.key_agg,
        faithfulness_score=0.95,
        completeness_score=0.90,
        rewrite_rounds=1,
        elapsed_ms=1234,
    )
    task = get_chapter_task(engine, "task_001", 1)
    assert task is not None
    assert task["status"] == "COMPLETED"
    assert task["rewrite_rounds"] == 1

    block = InterpretationBlock(
        block_id="c1_b1",
        chapter_no=1,
        seq_no=1,
        block_type=BlockType.BOOK_CONTENT,
        content="本段解读原书关于制针工场分工提升效率的核心论述。",
        cited_para_ids=["c1_s1_p1"],
        short_quotes=["劳动生产力上最大的增进，似乎都是分工的结果。"],
        recall_links=[
            RecallLink(
                anchor_text="分工概念",
                target_chapter_no=1,
                target_para_id="c1_s1_p1",
                reason="首次出现",
            )
        ],
    )
    replace_chapter_blocks(engine, "task_001", "wealth_of_nations", 1, [block])
    replace_chapter_blocks(engine, "task_001", "wealth_of_nations", 1, [block])

    card = CritiqueCard(
        card_id="c1_card1",
        chapter_no=1,
        claim_text="制针工场通过分工使产量大幅倍增。",
        argument_skeleton=ArgumentSkeleton(
            premise="18道工序拆分", evidence_type="案例观察", conclusion="人均日产数千枚"
        ),
        verdict=VerdictType.SUPPORTED,
        reasoning="经典经济学案例获广泛引用。",
        evidences=[
            EvidenceItem(
                evidence_id="E1",
                source="wikipedia",
                title="Division of labour",
                url="https://en.wikipedia.org/wiki/Division_of_labour",
                snippet="Adam Smith pin factory example",
                relevance_score=0.95,
            )
        ],
    )
    replace_chapter_critique_cards(engine, "task_001", "wealth_of_nations", 1, [card])
    replace_chapter_critique_cards(engine, "task_001", "wealth_of_nations", 1, [card])

    with Session(engine) as session:
        assert session.scalar(select(func.count(ChapterCompileTaskORM.id))) == 1
        assert session.scalar(select(func.count(InterpretationBlockORM.id))) == 1
        assert session.scalar(select(func.count(CritiqueCardORM.id))) == 1

    cost = estimate_token_cost_cny(
        "deepseek-flash", prompt_tokens=100_000, completion_tokens=20_000, cache_hit_tokens=50_000
    )
    assert cost > 0
