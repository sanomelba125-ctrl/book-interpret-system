# -*- coding: utf-8 -*-
"""阶段二全链路验收单元测试：分阶段推理配置、DB补丁、双源隔离、闭环重写与降级、多级哈希续跑、合成扰动评测。"""
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import BaseModel

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.config import ProbeSettings
from core.db import (
    build_engine,
    count_table_rows,
    get_chapter_blocks,
    get_chapter_paragraphs,
    get_chapter_task,
    get_task_summary,
    init_db,
    patch_chapter_task,
    replace_chapter_blocks,
    upsert_book,
    upsert_paragraphs,
)
from core.llm_client import LLMClient
from core.schemas import (
    BlockType,
    CopyrightPolicy,
    ErrorType,
    EvalReport,
    GCEMBEntry,
    InterpretationBlock,
    KeyfactItem,
    ParagraphNode,
    PerturbationSample,
    RecallLink,
)
from eval.synth_perturb import (
    build_perturbation_dataset,
    run_perturbation_benchmark,
)
from pipeline.graph_book import run_book_compilation
from pipeline.graph_chapter import (
    generate_chapter_blocks,
    make_block_id,
    merge_gcemb,
    run_chapter_subgraph,
)
from pipeline.parser import ParsedBook, ParsedChapter
from pipeline.track1_eval import (
    degrade_failed_blocks,
    evaluate_chapter_blocks,
    rewrite_chapter_blocks,
    split_sentences,
)


def _make_sample_parsed_book(book_id: str = "stage2_test_book") -> ParsedBook:
    ch1_paras = [
        ParagraphNode(
            book_id=book_id,
            chapter_no=1,
            section_no=1,
            para_id=f"{book_id[:10]}_c1_s1_p1",
            text=(
                "在制针工场中，将工序拆分为18道独立操作后，10名工人每日可共同制造48000枚针，"
                "相当于平均每人每日生产4800枚。"
            ),
            char_len=0,
        ),
        ParagraphNode(
            book_id=book_id,
            chapter_no=1,
            section_no=2,
            para_id=f"{book_id[:10]}_c1_s2_p2",
            text=(
                "亚当·斯密在1776年出版的著作中指出，分工受限于市场范围大小，"
                "水运交通开拓了更广阔的交易市场。"
            ),
            char_len=0,
        ),
    ]
    ch2_paras = [
        ParagraphNode(
            book_id=book_id,
            chapter_no=2,
            section_no=1,
            para_id=f"{book_id[:10]}_c2_s1_p1",
            text=(
                "分工与交换倾向紧密相连，当市场范围扩大后，劳动生产率提高并促进货币与资本积累。"
            ),
            char_len=0,
        ),
        ParagraphNode(
            book_id=book_id,
            chapter_no=2,
            section_no=1,
            para_id=f"{book_id[:10]}_c2_s1_p2",
            text=(
                "1965年巴菲特接管伯克希尔·哈撒韦公司时，该企业仍是一家经营承压的纺织厂，"
                "随后逐步转型为多元资本配置平台。"
            ),
            char_len=0,
        ),
    ]
    return ParsedBook(
        book_id=book_id,
        title="阶段二测试书",
        author="Test Author",
        source_path="synthetic://stage2_test_book",
        chapters=[
            ParsedChapter(
                chapter_no=1,
                chapter_title="第一章 分工与市场范围",
                raw_text="\n".join(p.text for p in ch1_paras),
                paragraphs=ch1_paras,
            ),
            ParsedChapter(
                chapter_no=2,
                chapter_title="第二章 交换与资本积累",
                raw_text="\n".join(p.text for p in ch2_paras),
                paragraphs=ch2_paras,
            ),
        ],
    )


def _make_fake_resp(payload: dict[str, Any], prompt_tokens: int = 100, completion_tokens: int = 50) -> Any:
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(payload, ensure_ascii=False)))],
        usage=SimpleNamespace(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            prompt_cache_hit_tokens=20,
        ),
    )


def test_1_reasoning_effort_resolution_and_timeout_cooldown() -> None:
    settings = ProbeSettings()
    assert settings.llm_keyfacts_reasoning_effort == "low"
    assert settings.llm_gcemb_reasoning_effort == "low"
    assert settings.llm_gen_reasoning_effort == "medium"
    assert settings.llm_eval_reasoning_effort == "high"
    assert settings.llm_rewrite_reasoning_effort == "medium"
    assert settings.llm_max_stream_sec == 120.0
    assert settings.eval_faithfulness_threshold == 0.85
    assert settings.eval_completeness_threshold == 0.80

    assert settings.resolve_reasoning_effort("keyfacts") == "low"
    assert settings.resolve_reasoning_effort("gcemb") == "low"
    assert settings.resolve_reasoning_effort("gen") == "medium"
    assert settings.resolve_reasoning_effort("generate") == "medium"
    assert settings.resolve_reasoning_effort("eval") == "high"
    assert settings.resolve_reasoning_effort("track1_eval") == "high"
    assert settings.resolve_reasoning_effort("rewrite") == "medium"
    assert settings.resolve_reasoning_effort("targeted_rewrite") == "medium"
    assert settings.resolve_reasoning_effort("") == settings.llm_reasoning_effort
    assert settings.resolve_reasoning_effort("unknown_stage") == settings.llm_reasoning_effort

    class _Out(BaseModel):
        ok: bool

    seen_kwargs: list[dict[str, Any]] = []
    call_counter = {"n": 0}

    def _create(**kw: Any) -> Any:
        seen_kwargs.append(dict(kw))
        call_counter["n"] += 1
        # 第1次调用（非dict原始JSON字符串）验证 json_repair 容错重试
        if call_counter["n"] == 1:
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content='"just_a_string"'))],
                usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
            )
        return _make_fake_resp({"ok": True})

    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=_create)))
    llm = LLMClient(
        api_key="dummy",
        default_model="deepseek-flash",
        reasoning_effort="max",
        max_tokens=4096,
        max_retries=2,
        min_interval_sec=0.0,
        client=fake_client,
    )
    res, _ = llm.chat_json("sys", "usr", _Out, stage="override", reasoning_effort="low", max_tokens=1024)
    assert res.ok is True
    assert seen_kwargs[0]["reasoning_effort"] == "low"
    assert seen_kwargs[0]["max_tokens"] == 1024
    assert seen_kwargs[1]["reasoning_effort"] == "low"

    # reasoning_effort="none" 时，不得向底层 API 传递 reasoning_effort 字段
    seen_kwargs.clear()
    res_none, _ = llm.chat_json("sys", "usr", _Out, stage="omit_effort", reasoning_effort="none")
    assert res_none.ok is True
    assert "reasoning_effort" not in seen_kwargs[0]

    # TimeoutError 耗尽重试后应将主模型冷却 ~45s 并切换备选模型
    fb_calls: list[str] = []

    def _timeout_then_fb(**kw: Any) -> Any:
        m = kw["model"]
        fb_calls.append(m)
        if m == "deepseek-flash":
            raise TimeoutError("simulated timeout")
        return _make_fake_resp({"ok": True})

    llm_timeout = LLMClient(
        api_key="dummy",
        default_model="deepseek-flash",
        max_retries=2,
        min_interval_sec=0.0,
        fallback_models=["sensenova-6.8-flash"],
        client=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=_timeout_then_fb))),
    )
    res_fb, rec_fb = llm_timeout.chat_json("sys", "usr", _Out, stage="timeout_fb", allow_fallback=True)
    t_after = time.monotonic()
    assert res_fb.ok is True
    assert rec_fb.model == "sensenova-6.8-flash"
    assert rec_fb.fallback_used is True
    cd_until = llm_timeout._model_cooldown_until.get("deepseek-flash", 0.0)
    assert 43.0 <= (cd_until - t_after) <= 46.0

    # 冷却期内再次调用，应优先请求备选模型而非已冷却的主模型
    fb_calls.clear()
    res_fb2, _ = llm_timeout.chat_json("sys", "usr", _Out, stage="timeout_fb_2", allow_fallback=True)
    assert res_fb2.ok is True
    assert fb_calls == ["sensenova-6.8-flash"]


def test_2_db_patch_chapter_task_and_roundtrip_helpers(tmp_path: Path) -> None:
    db_path = tmp_path / "stage2_db.db"
    engine = build_engine(f"sqlite:///{db_path.as_posix()}")
    init_db(engine)

    book_id = "db_roundtrip_book"
    upsert_book(engine, book_id=book_id, title="测试书", author="Tester", total_chapters=1)
    paras = [
        ParagraphNode(book_id=book_id, chapter_no=1, section_no=2, para_id="c1_s2_p2", text="第二节段", char_len=0),
        ParagraphNode(book_id=book_id, chapter_no=1, section_no=1, para_id="c1_s1_p1", text="第一节段", char_len=0),
    ]
    upsert_paragraphs(engine, paras)
    loaded_paras = get_chapter_paragraphs(engine, book_id, 1)
    assert [p.para_id for p in loaded_paras] == ["c1_s1_p1", "c1_s2_p2"]

    patch_chapter_task(
        engine,
        task_id="t_patch",
        book_id=book_id,
        chapter_no=1,
        status="GENERATED",
        key_parse="kp_001",
        key_gen="kg_001",
    )
    patch_chapter_task(
        engine,
        task_id="t_patch",
        book_id=book_id,
        chapter_no=1,
        status="EVALUATED",
        key_eval="ke_001",
        faithfulness_score=0.92,
        completeness_score=0.88,
        rewrite_rounds=1,
    )
    row = get_chapter_task(engine, "t_patch", 1)
    assert row is not None
    assert row["status"] == "EVALUATED"
    assert row["key_parse"] == "kp_001"
    assert row["key_gen"] == "kg_001"
    assert row["key_eval"] == "ke_001"
    assert row["faithfulness_score"] == pytest.approx(0.92)
    assert row["rewrite_rounds"] == 1

    with pytest.raises(ValueError):
        patch_chapter_task(engine, "t_patch", book_id, 1, nonexistent_col="bad")

    blocks = [
        InterpretationBlock(
            block_id="blk_02",
            chapter_no=1,
            seq_no=2,
            block_type=BlockType.EXTERNAL_EXTENSION,
            content="书外延伸讨论。",
            cited_para_ids=[],
            short_quotes=[],
            recall_links=[],
        ),
        InterpretationBlock(
            block_id="blk_01",
            chapter_no=1,
            seq_no=1,
            block_type=BlockType.BOOK_CONTENT,
            content="原书内容解读。",
            cited_para_ids=["c1_s1_p1"],
            short_quotes=["第一节段"],
            recall_links=[
                RecallLink(anchor_text="核心概念", target_chapter_no=1, target_para_id="c1_s1_p1", reason="测试")
            ],
            rewrite_round=1,
        ),
    ]
    replace_chapter_blocks(engine, "t_patch", book_id, 1, blocks)
    loaded_blocks = get_chapter_blocks(engine, "t_patch", 1)
    assert [b.block_id for b in loaded_blocks] == ["blk_01", "blk_02"]
    assert loaded_blocks[0].block_type == BlockType.BOOK_CONTENT
    assert loaded_blocks[0].recall_links[0].target_para_id == "c1_s1_p1"
    assert loaded_blocks[1].block_type == BlockType.EXTERNAL_EXTENSION

    counts_all = count_table_rows(engine, "t_patch")
    counts_c1 = count_table_rows(engine, "t_patch", chapter_no=1)
    assert counts_all == {"tasks": 1, "blocks": 2, "critique_cards": 0}
    assert counts_c1 == {"tasks": 1, "blocks": 2, "critique_cards": 0}

    summary = get_task_summary(engine, "t_patch")
    assert len(summary) == 1
    assert summary[0]["chapter_no"] == 1


def test_3_external_extension_strict_isolation() -> None:
    book = _make_sample_parsed_book("ext_iso")
    ch1 = book.chapters[0]
    p1 = ch1.paragraphs[0]
    kf = KeyfactItem(
        fact_id="K1",
        section_no=1,
        statement="制针工场将工序拆分为18道操作后人均日产4800枚。",
        para_ids=[p1.para_id],
        quote_snippet=p1.text,
    )
    clean_book_blk = InterpretationBlock(
        block_id="B_clean",
        chapter_no=1,
        seq_no=1,
        block_type=BlockType.BOOK_CONTENT,
        content="制针工场将工序拆分为18道操作后人均日产4800枚。",
        cited_para_ids=[p1.para_id],
        short_quotes=[p1.text[:30]],
    )
    bad_book_blk = InterpretationBlock(
        block_id="B_bad",
        chapter_no=1,
        seq_no=2,
        block_type=BlockType.BOOK_CONTENT,
        content="制针工场将工序拆分为999道操作，该机制绝对保证所有国家都100%永远不会失败。",
        cited_para_ids=[p1.para_id],
        short_quotes=[p1.text[:30]],
    )
    ext_blk = InterpretationBlock(
        block_id="B_ext",
        chapter_no=1,
        seq_no=3,
        block_type=BlockType.EXTERNAL_EXTENSION,
        content="2099年现代经济学界评论：该观点在数字时代预测比特币将取代传统货币，绝对保证100%有效。",
        cited_para_ids=[],
        short_quotes=[],
        recall_links=[],
    )

    report, _ = evaluate_chapter_blocks(
        [clean_book_blk, bad_book_blk, ext_blk],
        [kf],
        ch1.paragraphs,
        mode="offline",
    )
    assert all(sp.block_id != "B_ext" for sp in report.error_spans)
    assert any(sp.block_id == "B_bad" for sp in report.error_spans)

    rewritten, _, _ = rewrite_chapter_blocks(
        [clean_book_blk, bad_book_blk, ext_blk],
        report,
        [kf],
        ch1.paragraphs,
        round_no=1,
        mode="offline",
    )
    ext_after_rw = next(b for b in rewritten if b.block_id == "B_ext")
    assert ext_after_rw.model_dump() == ext_blk.model_dump()

    degraded, _, _ = degrade_failed_blocks(
        [clean_book_blk, bad_book_blk, ext_blk],
        report,
        [kf],
        ch1.paragraphs,
        round_no=2,
    )
    ext_after_deg = next(b for b in degraded if b.block_id == "B_ext")
    assert ext_after_deg.model_dump() == ext_blk.model_dump()

    # 即使 LLM 在 EXTERNAL_EXTENSION 中强行塞入 cited_para_ids / short_quotes / recall_links，生成层必须强制清空
    llm_payload = {
        "blocks": [
            {
                "block_type": "BOOK_CONTENT",
                "content": "制针工场将工序拆分为18道操作后人均日产4800枚。",
                "cited_para_ids": [p1.para_id],
                "short_quotes": [p1.text[:40]],
                "recall_links": [],
            },
            {
                "block_type": "EXTERNAL_EXTENSION",
                "content": "外部延伸视角分析现代产业链分工。",
                "cited_para_ids": [p1.para_id],
                "short_quotes": ["不应该出现的引文"],
                "recall_links": [
                    {
                        "anchor_text": "分工",
                        "target_chapter_no": 1,
                        "target_para_id": p1.para_id,
                        "reason": "违规引用",
                    }
                ],
            },
        ]
    }
    mock_llm = LLMClient(
        api_key="dummy",
        min_interval_sec=0.0,
        client=SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **kw: _make_fake_resp(llm_payload)))
        ),
    )
    gen_blocks, _ = generate_chapter_blocks(
        ch1,
        [kf],
        gcemb_in=[],
        copyright_policy=CopyrightPolicy.PUBLIC_DOMAIN,
        mode="llm",
        llm_client=mock_llm,
    )
    gen_ext = [b for b in gen_blocks if b.block_type == BlockType.EXTERNAL_EXTENSION]
    assert len(gen_ext) >= 1
    assert gen_ext[0].cited_para_ids == []
    assert gen_ext[0].short_quotes == []
    assert gen_ext[0].recall_links == []


def test_4_coordinate_level_rewrite_preserves_untargeted_blocks() -> None:
    book = _make_sample_parsed_book("coord_rw")
    ch1 = book.chapters[0]
    p1, p2 = ch1.paragraphs
    kfs = [
        KeyfactItem(fact_id="K1", section_no=1, statement="制针工场将工序拆分为18道独立操作。", para_ids=[p1.para_id], quote_snippet=p1.text),
        KeyfactItem(fact_id="K2", section_no=2, statement="亚当·斯密在1776年指出分工受限于市场范围。", para_ids=[p2.para_id], quote_snippet=p2.text),
    ]
    clean_blk = InterpretationBlock(
        block_id="B1_clean",
        chapter_no=1,
        seq_no=1,
        block_type=BlockType.BOOK_CONTENT,
        content="制针工场将工序拆分为18道独立操作，10名工人每日共生产48000枚针。",
        cited_para_ids=[p1.para_id],
        short_quotes=[p1.text[:40]],
        rewrite_round=0,
    )
    faulty_blk = InterpretationBlock(
        block_id="B2_faulty",
        chapter_no=1,
        seq_no=2,
        block_type=BlockType.BOOK_CONTENT,
        content="亚当·斯密在1999年出版著作，该观点绝对保证所有国家都100%零成本增长。",
        cited_para_ids=[p2.para_id],
        short_quotes=[p2.text[:40]],
        rewrite_round=0,
    )
    ext_blk = InterpretationBlock(
        block_id="B3_ext",
        chapter_no=1,
        seq_no=3,
        block_type=BlockType.EXTERNAL_EXTENSION,
        content="外部延伸：工业革命时期的手工业协作演变。",
        cited_para_ids=[],
        short_quotes=[],
        rewrite_round=0,
    )
    report, _ = evaluate_chapter_blocks([clean_blk, faulty_blk, ext_blk], kfs, ch1.paragraphs, mode="offline")
    assert all(sp.block_id == "B2_faulty" for sp in report.error_spans)

    updated, diffs, _ = rewrite_chapter_blocks(
        [clean_blk, faulty_blk, ext_blk],
        report,
        kfs,
        ch1.paragraphs,
        round_no=1,
        mode="offline",
    )
    b1_after = next(b for b in updated if b.block_id == "B1_clean")
    b2_after = next(b for b in updated if b.block_id == "B2_faulty")
    b3_after = next(b for b in updated if b.block_id == "B3_ext")

    assert b1_after.content == clean_blk.content
    assert b1_after.rewrite_round == 0
    assert b3_after.content == ext_blk.content
    assert b3_after.rewrite_round == 0

    assert b2_after.rewrite_round == 1
    assert b2_after.content != faulty_blk.content
    assert any(d.block_id == "B2_faulty" and d.changed and d.unified_diff.strip() for d in diffs)
    assert all(d.block_id != "B1_clean" for d in diffs if d.changed)


def test_5_conciseness_ratio_strictly_observational() -> None:
    long_source_text = "分工通过提升工人熟练度并减少工序切换时间来增进劳动生产率。" * 12  # ~360 chars
    p1 = ParagraphNode(
        book_id="concise_bk",
        chapter_no=1,
        section_no=1,
        para_id="p_long",
        text=long_source_text,
        char_len=0,
    )
    kf = KeyfactItem(
        fact_id="K1",
        section_no=1,
        statement="分工提高熟练度并减少切换时间。",
        para_ids=["p_long"],
        quote_snippet=long_source_text[:80],
    )

    # 极简表达（conciseness_ratio 约 0.05），无错且覆盖要点 -> 不得触发重写
    terse_blk = InterpretationBlock(
        block_id="B_terse",
        chapter_no=1,
        seq_no=1,
        block_type=BlockType.BOOK_CONTENT,
        content="分工提高熟练度并减少切换时间。",
        cited_para_ids=["p_long"],
        short_quotes=[long_source_text[:40]],
    )
    rep_terse, _ = evaluate_chapter_blocks([terse_blk], [kf], [p1], mode="offline")
    assert rep_terse.conciseness_ratio is not None and rep_terse.conciseness_ratio < 0.1
    assert rep_terse.error_spans == []
    assert rep_terse.completeness_score == 1.0
    assert rep_terse.need_rewrite is False

    # 极长忠实表达（conciseness_ratio > 2.5），无错误 -> 同样不得触发重写
    short_p = ParagraphNode(
        book_id="concise_bk",
        chapter_no=1,
        section_no=1,
        para_id="p_short",
        text="分工提升劳动生产率。",
        char_len=0,
    )
    kf_short = KeyfactItem(
        fact_id="K_s",
        section_no=1,
        statement="分工提升劳动生产率。",
        para_ids=["p_short"],
        quote_snippet="分工提升劳动生产率。",
    )
    verbose_text = "这段解读说明分工提升劳动生产率，围绕同一核心机理展开忠实阐述。" * 3
    verbose_blk = InterpretationBlock(
        block_id="B_verbose",
        chapter_no=1,
        seq_no=1,
        block_type=BlockType.BOOK_CONTENT,
        content=verbose_text,
        cited_para_ids=["p_short"],
        short_quotes=["分工提升劳动生产率。"],
    )
    rep_verbose, _ = evaluate_chapter_blocks([verbose_blk], [kf_short], [short_p], mode="offline")
    assert rep_verbose.conciseness_ratio is not None and rep_verbose.conciseness_ratio > 2.5
    assert rep_verbose.error_spans == []
    assert rep_verbose.completeness_score == 1.0
    assert rep_verbose.need_rewrite is False


def test_6_cyclic_rewrite_convergence_offline_and_mock_llm(tmp_path: Path) -> None:
    book = _make_sample_parsed_book("cycle_conv")
    ch1 = book.chapters[0]
    p1, p2 = ch1.paragraphs
    settings = ProbeSettings(database_url=f"sqlite:///{(tmp_path / 'conv.db').as_posix()}")
    engine = build_engine(settings.database_url)
    init_db(engine)

    # (1) Offline 模式：inject_fault_once=True 触发一轮重写并收敛通过
    res_off = run_chapter_subgraph(
        chapter=ch1,
        engine=engine,
        settings=settings,
        task_id="t_conv_off",
        copyright_policy=CopyrightPolicy.PUBLIC_DOMAIN,
        gcemb_in=[],
        mode="offline",
        inject_fault_once=True,
        max_rewrite_rounds=2,
    )
    assert res_off["eval_report"].need_rewrite is False
    assert res_off["eval_report"].faithfulness_score >= 0.85
    assert any(b.rewrite_round >= 1 for b in res_off["blocks"] if b.block_type == BlockType.BOOK_CONTENT)
    assert len(res_off["diffs"]) >= 1
    assert all(not b.degraded_to_quote for b in res_off["blocks"])

    # (2) Mock-LLM 模式：首轮评估报错 -> 定点重写修复 -> 次轮评估通过
    eval_round = {"n": 0}

    def _mock_create(**kw: Any) -> Any:
        sys_txt = kw["messages"][0]["content"] + "\n" + kw["messages"][1]["content"]
        if "图书事实抽取助手" in sys_txt:
            return _make_fake_resp(
                {
                    "items": [
                        {
                            "statement": "制针工场将工序拆分为18道操作，人均日产4800枚。",
                            "para_ids": [p1.para_id],
                            "quote_snippet": p1.text[:60],
                        },
                        {
                            "statement": "亚当·斯密在1776年指出分工受限于市场范围。",
                            "para_ids": [p2.para_id],
                            "quote_snippet": p2.text[:60],
                        },
                    ]
                }
            )
        if "知识图谱概念抽取助手" in sys_txt:
            return _make_fake_resp(
                {
                    "items": [
                        {
                            "concept": "分工",
                            "aliases": ["division of labour"],
                            "first_para_id": p1.para_id,
                            "brief_def": "将生产过程拆分为独立工序以提升效率。",
                        }
                    ]
                }
            )
        if "图书解读质检员" in sys_txt:
            eval_round["n"] += 1
            if eval_round["n"] == 1:
                return _make_fake_resp(
                    {
                        "error_spans": [
                            {
                                "block_id": make_block_id(book.book_id, 1, 1),
                                "sentence_idx": 0,
                                "error_type": "NUMBER_DATE_ERROR",
                                "evidence_para_id": p1.para_id,
                                "reason": "人数误写为99名",
                            }
                        ],
                        "fact_alignments": [
                            {"fact_id": "C01_S01_B1_K01", "covered": True, "matched_block_ids": [make_block_id(book.book_id, 1, 1)]},
                            {"fact_id": "C01_S02_B1_K01", "covered": True, "matched_block_ids": [make_block_id(book.book_id, 1, 2)]},
                        ],
                    }
                )
            return _make_fake_resp(
                {
                    "error_spans": [],
                    "fact_alignments": [
                        {"fact_id": "C01_S01_B1_K01", "covered": True, "matched_block_ids": [make_block_id(book.book_id, 1, 1)]},
                        {"fact_id": "C01_S02_B1_K01", "covered": True, "matched_block_ids": [make_block_id(book.book_id, 1, 2)]},
                    ],
                }
            )
        if "定点纠偏改写器" in sys_txt:
            return _make_fake_resp(
                {
                    "rewrites": [
                        {
                            "block_id": make_block_id(book.book_id, 1, 1),
                            "content": "在制针工场中，10名工人分担18道工序，人均日产4800枚。",
                            "cited_para_ids": [p1.para_id],
                            "short_quotes": [p1.text[:50]],
                        }
                    ]
                }
            )
        # 默认 generate_blocks
        return _make_fake_resp(
            {
                "blocks": [
                    {
                        "block_type": "BOOK_CONTENT",
                        "content": "在制针工场中，99名工人分担18道工序，人均日产4800枚。",
                        "cited_para_ids": [p1.para_id],
                        "short_quotes": [p1.text[:50]],
                        "recall_links": [],
                    },
                    {
                        "block_type": "BOOK_CONTENT",
                        "content": "亚当·斯密在1776年指出分工受限于市场范围。",
                        "cited_para_ids": [p2.para_id],
                        "short_quotes": [p2.text[:50]],
                        "recall_links": [],
                    },
                    {
                        "block_type": "EXTERNAL_EXTENSION",
                        "content": "书外拓展：现代制造业通过流水线进一步深化专业化分工。",
                        "cited_para_ids": [],
                        "short_quotes": [],
                        "recall_links": [],
                    },
                ]
            }
        )

    mock_llm = LLMClient(
        api_key="dummy",
        min_interval_sec=0.0,
        client=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=_mock_create))),
    )
    res_llm = run_chapter_subgraph(
        chapter=ch1,
        engine=engine,
        settings=settings,
        task_id="t_conv_llm",
        copyright_policy=CopyrightPolicy.PUBLIC_DOMAIN,
        gcemb_in=[],
        mode="llm",
        llm_client=mock_llm,
        max_rewrite_rounds=2,
    )
    assert eval_round["n"] == 2
    assert res_llm["eval_report"].faithfulness_score == 1.0
    assert res_llm["eval_report"].need_rewrite is False
    assert res_llm["blocks"][0].rewrite_round == 1
    assert res_llm["blocks"][1].rewrite_round == 0
    assert res_llm["blocks"][2].rewrite_round == 0


def test_7_max_retry_triggers_degrade_failed_blocks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    book = _make_sample_parsed_book("max_retry_deg")
    ch1 = book.chapters[0]
    p1 = ch1.paragraphs[0]
    settings = ProbeSettings(database_url=f"sqlite:///{(tmp_path / 'deg.db').as_posix()}")
    engine = build_engine(settings.database_url)
    init_db(engine)

    # 强制每次评估都报告第1块句0存在错误，以验证 max_rewrite_rounds=2 后精确退出并降级
    import pipeline.graph_chapter as gc_mod

    def _always_fail_eval(blocks, keyfacts, paragraphs, **kwargs):
        b0 = next(b for b in blocks if b.block_type == BlockType.BOOK_CONTENT)
        sents = split_sentences(b0.content)
        s0 = sents[0] if sents else b0.content
        from core.schemas import ErrorSpan

        rep = EvalReport(
            faithfulness_score=0.5,
            completeness_score=1.0,
            conciseness_ratio=0.5,
            error_spans=[
                ErrorSpan(
                    block_id=b0.block_id,
                    sentence_idx=0,
                    sentence_text=s0,
                    error_type=ErrorType.FACT_ERROR,
                    evidence_para_id=p1.para_id,
                    reason="模拟持续不通过的错误",
                )
            ],
            missing_fact_ids=[],
            need_rewrite=True,
        )
        return rep, []

    monkeypatch.setattr(gc_mod, "evaluate_chapter_blocks", _always_fail_eval)

    res = run_chapter_subgraph(
        chapter=ch1,
        engine=engine,
        settings=settings,
        task_id="t_deg",
        copyright_policy=CopyrightPolicy.PUBLIC_DOMAIN,
        gcemb_in=[],
        mode="offline",
        max_rewrite_rounds=2,
    )
    b0_final = next(b for b in res["blocks"] if b.block_type == BlockType.BOOK_CONTENT)
    ext_final = next(b for b in res["blocks"] if b.block_type == BlockType.EXTERNAL_EXTENSION)
    assert b0_final.degraded_to_quote is True
    assert "原文短引文降级" in b0_final.content
    assert len(b0_final.short_quotes) == 1
    assert len(b0_final.short_quotes[0]) <= 100
    assert ext_final.degraded_to_quote is False
    assert any(d.degraded_to_quote for d in res["diffs"])


def test_8_gcemb_merge_and_recall_link_anti_hallucination() -> None:
    g1 = [
        GCEMBEntry(
            concept="Division of Labour",
            aliases=["分工"],
            first_chapter_no=1,
            first_para_id="ch1_p1",
            brief_def="工序专业化拆分。",
        )
    ]
    g2 = [
        GCEMBEntry(
            concept="division of labour",
            aliases=["劳动分工", "分工"],
            first_chapter_no=2,
            first_para_id="ch2_p1",
            brief_def="重复定义不应覆盖首章坐标。",
        ),
        GCEMBEntry(
            concept="Capital",
            aliases=["资本"],
            first_chapter_no=2,
            first_para_id="ch2_p2",
            brief_def="用于再生产的资产积累。",
        ),
    ]
    merged = merge_gcemb(g1, g2)
    assert len(merged) == 2
    div_entry = next(e for e in merged if e.concept.lower() == "division of labour")
    assert div_entry.first_chapter_no == 1
    assert div_entry.first_para_id == "ch1_p1"
    assert set(div_entry.aliases) == {"分工", "劳动分工"}

    book = _make_sample_parsed_book("recall_guard")
    ch2 = book.chapters[1]
    p2 = ch2.paragraphs[0]
    kf2 = KeyfactItem(
        fact_id="K2_1",
        section_no=1,
        statement="分工与交换倾向紧密相连。",
        para_ids=[p2.para_id],
        quote_snippet=p2.text[:60],
    )
    # 模拟 LLM 输出 3 条 recall_links：1条合法(Ch1且para_id在gcemb_in)、1条前向(target>=2)、1条伪造para_id
    payload = {
        "blocks": [
            {
                "block_type": "BOOK_CONTENT",
                "content": "本章延续第一章的分工概念并探讨交换倾向。",
                "cited_para_ids": [p2.para_id],
                "short_quotes": [p2.text[:50]],
                "recall_links": [
                    {
                        "anchor_text": "分工",
                        "target_chapter_no": 1,
                        "target_para_id": "ch1_p1",
                        "reason": "前章首现",
                    },
                    {
                        "anchor_text": "未来引用",
                        "target_chapter_no": 2,
                        "target_para_id": "ch2_p1",
                        "reason": "禁止同章或前向引用",
                    },
                    {
                        "anchor_text": "伪造锚点",
                        "target_chapter_no": 1,
                        "target_para_id": "FAKE_CH1_P999",
                        "reason": "不存在的para_id",
                    },
                ],
            },
            {
                "block_type": "EXTERNAL_EXTENSION",
                "content": "外部延伸：制度经济学视角下的交易费用。",
                "cited_para_ids": [],
                "short_quotes": [],
                "recall_links": [],
            },
        ]
    }
    mock_llm = LLMClient(
        api_key="dummy",
        min_interval_sec=0.0,
        client=SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **kw: _make_fake_resp(payload)))
        ),
    )
    blocks, _ = generate_chapter_blocks(ch2, [kf2], gcemb_in=g1, mode="llm", llm_client=mock_llm)
    book_blks = [b for b in blocks if b.block_type == BlockType.BOOK_CONTENT]
    assert len(book_blks) == 1
    assert len(book_blks[0].recall_links) == 1
    assert book_blks[0].recall_links[0].target_chapter_no == 1
    assert book_blks[0].recall_links[0].target_para_id == "ch1_p1"


def test_9_multi_level_hash_resume_and_cache_invalidation(tmp_path: Path) -> None:
    book = _make_sample_parsed_book("resume_bk")
    db_path = tmp_path / "resume.db"
    gcemb_path = tmp_path / "gcemb_resume.json"
    settings = ProbeSettings(database_url=f"sqlite:///{db_path.as_posix()}")
    engine = build_engine(settings.database_url)
    init_db(engine)

    llm_calls = {"count": 0, "stages": []}

    def _counting_create(**kw: Any) -> Any:
        llm_calls["count"] += 1
        sys_txt = kw["messages"][0]["content"] + "\n" + kw["messages"][1]["content"]
        if "图书事实抽取助手" in sys_txt:
            llm_calls["stages"].append("keyfacts")
            pid = book.chapters[0].paragraphs[0].para_id if "第 1 章" in sys_txt else book.chapters[1].paragraphs[0].para_id
            ptxt = book.chapters[0].paragraphs[0].text if "第 1 章" in sys_txt else book.chapters[1].paragraphs[0].text
            return _make_fake_resp(
                {
                    "items": [
                        {
                            "statement": "制针工场通过18道工序分工提升效率。" if "第 1 章" in sys_txt else "分工与交换倾向促进资本积累。",
                            "para_ids": [pid],
                            "quote_snippet": ptxt[:60],
                        }
                    ]
                }
            )
        if "知识图谱概念抽取助手" in sys_txt:
            llm_calls["stages"].append("gcemb")
            pid = book.chapters[0].paragraphs[0].para_id if "第 1 章" in sys_txt else book.chapters[1].paragraphs[0].para_id
            return _make_fake_resp(
                {
                    "items": [
                        {
                            "concept": "分工" if "第 1 章" in sys_txt else "资本积累",
                            "aliases": [],
                            "first_para_id": pid,
                            "brief_def": "核心概念定义。",
                        }
                    ]
                }
            )
        if "图书解读质检员" in sys_txt:
            llm_calls["stages"].append("eval")
            ch_no = 1 if "第 1 章" in sys_txt or "C01_" in sys_txt else 2
            bid = make_block_id(book.book_id, ch_no, 1)
            fid = f"C0{ch_no}_S01_B1_K01"
            return _make_fake_resp(
                {
                    "error_spans": [],
                    "fact_alignments": [{"fact_id": fid, "covered": True, "matched_block_ids": [bid]}],
                }
            )
        llm_calls["stages"].append("gen")
        is_ch1 = "第 1 章" in sys_txt or book.chapters[0].paragraphs[0].para_id in sys_txt
        ch = book.chapters[0] if is_ch1 else book.chapters[1]
        pid = ch.paragraphs[0].para_id
        return _make_fake_resp(
            {
                "blocks": [
                    {
                        "block_type": "BOOK_CONTENT",
                        "content": ch.paragraphs[0].text,
                        "cited_para_ids": [pid],
                        "short_quotes": [ch.paragraphs[0].text[:50]],
                        "recall_links": [],
                    },
                    {
                        "block_type": "EXTERNAL_EXTENSION",
                        "content": "外部延伸解读。",
                        "cited_para_ids": [],
                        "short_quotes": [],
                        "recall_links": [],
                    },
                ]
            }
        )

    mock_llm = LLMClient(
        api_key="dummy",
        min_interval_sec=0.0,
        client=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=_counting_create))),
    )

    # (a) 首刷运行
    r1 = run_book_compilation(
        parsed_book=book,
        engine=engine,
        settings=settings,
        task_id="t_resume",
        mode="llm",
        llm_client=mock_llm,
        gcemb_path=gcemb_path,
    )
    assert llm_calls["count"] > 0
    rows_after_1 = count_table_rows(engine, "t_resume")
    assert rows_after_1["tasks"] == 2
    assert len(r1["chapters"]) == 2

    # 二刷完全相同参数 -> 全命中缓存，0 LLM 调用，DB 零重复行（含 Ch2 命中 Key_gen）
    llm_calls["count"] = 0
    llm_calls["stages"].clear()
    r2 = run_book_compilation(
        parsed_book=book,
        engine=engine,
        settings=settings,
        task_id="t_resume",
        mode="llm",
        llm_client=mock_llm,
        gcemb_path=gcemb_path,
    )
    assert llm_calls["count"] == 0
    for ch_res in r2["chapters"]:
        assert ch_res["cache_hits"] == {"parse": True, "gen": True, "eval": True}
    assert count_table_rows(engine, "t_resume") == rows_after_1

    # (b) 升级 eval_prompt_version -> gen 保持命中，仅重跑 eval
    settings_eval_bump = settings.model_copy(update={"eval_prompt_version": "eval-v2"})
    llm_calls["count"] = 0
    llm_calls["stages"].clear()
    r3 = run_book_compilation(
        parsed_book=book,
        engine=engine,
        settings=settings_eval_bump,
        task_id="t_resume",
        mode="llm",
        llm_client=mock_llm,
        gcemb_path=gcemb_path,
    )
    for ch_res in r3["chapters"]:
        assert ch_res["cache_hits"]["parse"] is True
        assert ch_res["cache_hits"]["gen"] is True
        assert ch_res["cache_hits"]["eval"] is False
    assert "gen" not in llm_calls["stages"]
    assert "eval" in llm_calls["stages"]
    assert count_table_rows(engine, "t_resume") == rows_after_1

    # (c) 升级 gen_prompt_version -> parse 保持命中，重跑 gen 与 eval
    settings_gen_bump = settings_eval_bump.model_copy(update={"gen_prompt_version": "gen-v2"})
    llm_calls["count"] = 0
    llm_calls["stages"].clear()
    r4 = run_book_compilation(
        parsed_book=book,
        engine=engine,
        settings=settings_gen_bump,
        task_id="t_resume",
        mode="llm",
        llm_client=mock_llm,
        gcemb_path=gcemb_path,
    )
    for ch_res in r4["chapters"]:
        assert ch_res["cache_hits"]["parse"] is True
        assert ch_res["cache_hits"]["gen"] is False
        assert ch_res["cache_hits"]["eval"] is False
    assert "gen" in llm_calls["stages"]
    assert "eval" in llm_calls["stages"]
    assert count_table_rows(engine, "t_resume") == rows_after_1


def test_10_restricted_sandbox_quote_limit_and_long_book_id_block_id(tmp_path: Path) -> None:
    long_book_id = "very_long_book_identifier_" + "x" * 34  # 60 chars
    assert len(long_book_id) == 60
    assert len(make_block_id(long_book_id, 12, 9)) <= 64

    long_para = "这是一个超过一百二十字的长段落用于校验受限沙盒模式下短引文强制截断规则，确保任何情况下都不会输出超过一百个字符的原文摘录内容。" * 3
    p1 = ParagraphNode(
        book_id=long_book_id,
        chapter_no=1,
        section_no=1,
        para_id="long_bk_c1_s1_p1",
        text=long_para,
        char_len=0,
    )
    book = ParsedBook(
        book_id=long_book_id,
        title="受限版权测试书",
        author="Tester",
        source_path="synthetic://sandbox",
        chapters=[
            ParsedChapter(
                chapter_no=1,
                chapter_title="第一章 沙盒合规",
                raw_text=long_para,
                paragraphs=[p1],
            )
        ],
    )
    settings = ProbeSettings(database_url=f"sqlite:///{(tmp_path / 'sandbox.db').as_posix()}")
    engine = build_engine(settings.database_url)
    init_db(engine)

    res = run_book_compilation(
        parsed_book=book,
        engine=engine,
        settings=settings,
        task_id="t_sandbox",
        copyright_policy=CopyrightPolicy.RESTRICTED_SANDBOX,
        mode="offline",
        gcemb_path=tmp_path / "gcemb_sandbox.json",
    )
    blocks = res["chapters"][0]["blocks"]
    assert len(blocks) >= 1
    for blk in blocks:
        assert len(blk.block_id) <= 64
        for q in blk.short_quotes:
            assert len(q) <= 100

    sample = PerturbationSample(
        sample_id="s1",
        book_id=long_book_id,
        chapter_no=1,
        para_id="p1",
        fact_id="f1",
        label_has_error=False,
        perturbation_type="CLEAN",
        original_sentence="原句",
        candidate_sentence="候选句",
        source_quote="长引文" * 50,
    )
    assert len(sample.source_quote) <= 100


def test_11_synthetic_perturbation_benchmark_offline_and_stratified_limit() -> None:
    samples, para_map, kf_map = build_perturbation_dataset()
    assert len(samples) == 30
    negatives = [s for s in samples if s.label_has_error]
    cleans = [s for s in samples if not s.label_has_error]
    assert len(negatives) == 18
    assert len(cleans) == 12

    neg_types = {s.perturbation_type for s in negatives}
    assert neg_types == {
        "NUMBER_MUTATION",
        "YEAR_MUTATION",
        "ATTRIBUTION_MUTATION",
        "UNSUPPORTED_EXTRAPOLATION",
    }
    assert {s.source_type for s in samples} >= {"corpus_english", "domain_chinese"}
    for s in samples:
        assert s.para_id in para_map
        assert s.fact_id in kf_map
        assert len(s.source_quote) <= 100

    report = run_perturbation_benchmark(mode="offline")
    assert report.total == 30
    assert report.positives == 18
    assert report.negatives == 12
    assert report.f1 >= 0.85
    assert report.false_positive_rate <= 0.15

    strat_report = run_perturbation_benchmark(mode="offline", live_limit=8)
    assert strat_report.total == 8
    assert set(strat_report.by_type.keys()) == {
        "NUMBER_MUTATION",
        "YEAR_MUTATION",
        "ATTRIBUTION_MUTATION",
        "UNSUPPORTED_EXTRAPOLATION",
        "CLEAN",
    }


def test_12_split_sentences_and_degrade_truncation_edge_cases() -> None:
    text = (
        "Dr. Smith and Mrs. Brown visited St. Paul in the U.S. (e.g. Vol. 1, Ch. 2, No. 3, i.e. 1.5% and 99.5%)! "
        "第二句中文？第三句中文；   "
    )
    sents = split_sentences(text)
    assert len(sents) == 3
    assert "Dr. Smith" in sents[0] and "99.5%" in sents[0]
    assert sents[1] == "第二句中文？"
    assert sents[2] == "第三句中文；"
    assert split_sentences("   \n\t  ") == []

    long_src = "亚当斯密在国富论中系统探讨了劳动分工与市场范围之间的内在联系，指出制针工场通过十八道独立工序极大提升了劳动生产率与人均产出水平，这一机制在各类手工业中普遍成立。" * 2
    p = ParagraphNode(book_id="bk_deg", chapter_no=1, section_no=1, para_id="p_deg", text=long_src, char_len=0)
    b_bad = InterpretationBlock(
        block_id="B_bad", chapter_no=1, seq_no=1, block_type=BlockType.BOOK_CONTENT,
        content="1999年所有国家都100%实现零成本增长。", cited_para_ids=["p_deg"],
    )
    b_ext = InterpretationBlock(
        block_id="B_ext", chapter_no=1, seq_no=2, block_type=BlockType.EXTERNAL_EXTENSION,
        content="外部延伸保持原样。", cited_para_ids=[],
    )
    rep, _ = evaluate_chapter_blocks([b_bad, b_ext], [], [p], mode="offline")
    deg_blocks, diffs, deg_ids = degrade_failed_blocks([b_bad, b_ext], rep, [], [p], round_no=2)
    assert deg_ids == ["B_bad"]
    assert deg_blocks[0].degraded_to_quote is True
    assert len(deg_blocks[0].short_quotes) == 1
    assert len(deg_blocks[0].short_quotes[0]) <= 100
    assert deg_blocks[0].short_quotes[0].endswith("…")
    assert deg_blocks[1].model_dump() == b_ext.model_dump()
    assert len(diffs) == 1 and diffs[0].degraded_to_quote is True
