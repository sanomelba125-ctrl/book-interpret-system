# -*- coding: utf-8 -*-
"""独立子进程强杀 (TerminateProcess) 断点续跑与增量重算验收套件。"""
from __future__ import annotations

import argparse
import json
import os
import queue
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.config import BASE_DIR
from core.db import build_engine, count_table_rows, get_chapter_blocks, get_chapter_task, init_db


def _spawn_until_fault_hook(
    cmd: list[str],
    env: dict[str, str],
    ready_marker: str,
    timeout_sec: float,
) -> tuple[int, str]:
    """启动子进程，实时监听 stdout 直到命中故障注入标记后立即强杀进程。"""
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )
    line_queue: queue.Queue[Optional[str]] = queue.Queue()
    captured: list[str] = []

    def _reader() -> None:
        assert proc.stdout is not None
        try:
            for line in proc.stdout:
                line_queue.put(line)
        finally:
            line_queue.put(None)

    t = threading.Thread(target=_reader, daemon=True)
    t.start()

    marker_hit = False
    deadline = time.monotonic() + timeout_sec
    try:
        while time.monotonic() < deadline:
            remaining = max(0.05, min(0.5, deadline - time.monotonic()))
            try:
                item = line_queue.get(timeout=remaining)
            except queue.Empty:
                if proc.poll() is not None:
                    break
                continue
            if item is None:
                break
            captured.append(item)
            if ready_marker in item:
                marker_hit = True
                proc.kill()
                break

        if not marker_hit:
            if proc.poll() is None:
                proc.kill()
            rc = proc.wait(timeout=5)
            raise RuntimeError(
                f"未在 {timeout_sec}s 内捕获故障挂起标记 '{ready_marker}' (rc={rc})\n"
                + "".join(captured[-30:])
            )
        rc = proc.wait(timeout=5)
        return rc, "".join(captured)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
        if proc.stdout is not None:
            try:
                proc.stdout.close()
            except Exception:
                pass
        t.join(timeout=2)


def _run_stage3_subprocess(
    cmd: list[str],
    env: dict[str, str],
    timeout_sec: float,
) -> tuple[int, str]:
    """同步执行 run_stage3.py 子进程，保证超时或异常时强制清理子进程。"""
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )
    try:
        out, _ = proc.communicate(timeout=timeout_sec)
        return proc.returncode, out
    except subprocess.TimeoutExpired:
        proc.kill()
        out, _ = proc.communicate(timeout=5)
        raise RuntimeError(f"子进程执行超时 ({timeout_sec}s):\n{out[-1500:]}")
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def _inspect_db_duplicates(db_path: Path, task_id: str) -> dict[str, int]:
    """直接审计 SQLite 三表重复键情况。"""
    conn = sqlite3.connect(str(db_path))
    try:
        cur = conn.cursor()
        dup_tasks = cur.execute(
            "SELECT COUNT(*) FROM ("
            "  SELECT chapter_no FROM chapter_compile_tasks WHERE task_id = ? "
            "  GROUP BY chapter_no HAVING COUNT(*) > 1"
            ")",
            (task_id,),
        ).fetchone()[0]
        dup_blocks = cur.execute(
            "SELECT COUNT(*) FROM ("
            "  SELECT block_id FROM interpretation_blocks WHERE task_id = ? "
            "  GROUP BY block_id HAVING COUNT(*) > 1"
            ")",
            (task_id,),
        ).fetchone()[0]
        dup_cards = cur.execute(
            "SELECT COUNT(*) FROM ("
            "  SELECT card_id FROM critique_cards WHERE task_id = ? "
            "  GROUP BY card_id HAVING COUNT(*) > 1"
            ")",
            (task_id,),
        ).fetchone()[0]
        return {
            "dup_tasks": int(dup_tasks),
            "dup_blocks": int(dup_blocks),
            "dup_cards": int(dup_cards),
        }
    finally:
        conn.close()


def _base_cmd(
    epub_path: Path,
    task_id: str,
    chapters: str,
    db_url: str,
    gcemb_path: Path,
    report_out: Path,
    agg_prompt_version: Optional[str] = None,
) -> list[str]:
    cmd = [
        sys.executable,
        str(BASE_DIR / "run_stage3.py"),
        "--file",
        str(epub_path),
        "--book-id",
        "wealth_of_nations",
        "--chapters",
        chapters,
        "--mode",
        "offline",
        "--task-id",
        task_id,
        "--db-url",
        db_url,
        "--gcemb-path",
        str(gcemb_path),
        "--report-out",
        str(report_out),
    ]
    if agg_prompt_version:
        cmd.extend(["--agg-prompt-version", agg_prompt_version])
    return cmd


def _clean_env(extra: Optional[dict[str, str]] = None) -> dict[str, str]:
    env = os.environ.copy()
    env.pop("PROBE_FAULT_POINT", None)
    env.pop("PROBE_FAULT_MODE", None)
    env["PYTHONUNBUFFERED"] = "1"
    if extra:
        env.update(extra)
    return env


def run_fault_resume_suite(
    epub_path: Optional[Path] = None,
    work_dir: Optional[Path] = None,
    chapters: str = "1,2,3",
    timeout_sec: float = 45.0,
) -> dict[str, Any]:
    """
    在隔离临时 SQLite 与 GCEMB 文件上执行 4 组独立子进程强杀与缓存续跑验收：
    - scenario_a_kill_after_gen
    - scenario_b_kill_after_eval
    - scenario_c_full_cache_skip
    - scenario_d_incremental_agg_bump
    """
    t0_suite = time.perf_counter()
    target_epub = epub_path or (BASE_DIR / "corpus" / "wealth_of_nations.epub")

    tmp_ctx = None
    if work_dir is None:
        tmp_ctx = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        root_dir = Path(tmp_ctx.name)
    else:
        root_dir = Path(work_dir)
        root_dir.mkdir(parents=True, exist_ok=True)

    scenarios: list[dict[str, Any]] = []
    try:
        # ------------------------------------------------------------------
        # Scenario A: ch2:after_gen 进程强杀 -> 续跑验证仅重跑 Ch2 eval/agg 与 Ch3
        # ------------------------------------------------------------------
        t_a0 = time.perf_counter()
        scen_a_db = root_dir / "scen_a.db"
        scen_a_url = f"sqlite:///{scen_a_db.resolve().as_posix()}"
        scen_a_gcemb = root_dir / "scen_a_gcemb.json"
        scen_a_task = "fault_scen_a"

        cmd_a1 = _base_cmd(
            target_epub,
            scen_a_task,
            chapters,
            scen_a_url,
            scen_a_gcemb,
            root_dir / "scen_a_pass1.md",
        )
        rc_a1, _out_a1 = _spawn_until_fault_hook(
            cmd_a1,
            _clean_env({"PROBE_FAULT_POINT": "ch2:after_gen", "PROBE_FAULT_MODE": "hang"}),
            "[FAULT_HOOK] READY ch2:after_gen",
            timeout_sec=timeout_sec,
        )

        eng_a = build_engine(scen_a_url)
        try:
            init_db(eng_a)
            mid_ch1 = get_chapter_task(eng_a, scen_a_task, 1)
            mid_ch2 = get_chapter_task(eng_a, scen_a_task, 2)
            mid_ch3 = get_chapter_task(eng_a, scen_a_task, 3)
        finally:
            eng_a.dispose()

        assert rc_a1 != 0, f"强杀子进程应返回非零退出码，实际 {rc_a1}"
        assert mid_ch1 is not None and mid_ch1["status"] in ("COMPLETED", "COMPLETED_DEGRADED")
        assert all(
            bool(mid_ch1[k]) for k in ("key_parse", "key_gen", "key_eval", "key_agg")
        ), f"Ch1 应已固化 4 级哈希: {mid_ch1}"
        assert mid_ch2 is not None and mid_ch2["status"] == "GENERATED", f"Ch2 应停在 GENERATED: {mid_ch2}"
        assert mid_ch2["key_parse"] and mid_ch2["key_gen"]
        assert mid_ch2["key_eval"] == "" and mid_ch2["key_agg"] == ""
        assert mid_ch3 is None, f"Ch3 尚未开始应为 None，实际 {mid_ch3}"

        cmd_a2 = _base_cmd(
            target_epub,
            scen_a_task,
            chapters,
            scen_a_url,
            scen_a_gcemb,
            root_dir / "scen_a_resume.md",
        )
        rc_a2, out_a2 = _run_stage3_subprocess(cmd_a2, _clean_env(), timeout_sec=timeout_sec)
        assert rc_a2 == 0, f"Scenario A 续跑失败 rc={rc_a2}:\n{out_a2}"
        rep_a2 = json.loads((root_dir / "scen_a_resume.json").read_text(encoding="utf-8"))
        ch_map_a2 = {c["chapter_no"]: c for c in rep_a2["chapter_metrics"]}

        assert ch_map_a2[1]["status"] == "COMPLETED_CACHED"
        assert ch_map_a2[1]["cache_hits"] == {"parse": True, "gen": True, "eval": True, "agg": True}
        assert ch_map_a2[2]["cache_hits"] == {"parse": True, "gen": True, "eval": False, "agg": False}
        assert ch_map_a2[2]["status"] in ("COMPLETED", "COMPLETED_DEGRADED")
        assert ch_map_a2[3]["cache_hits"] == {"parse": False, "gen": False, "eval": False, "agg": False}
        assert ch_map_a2[3]["status"] in ("COMPLETED", "COMPLETED_DEGRADED")

        eng_a2 = build_engine(scen_a_url)
        try:
            rows_a2 = count_table_rows(eng_a2, scen_a_task)
            final_a_tasks = {i: get_chapter_task(eng_a2, scen_a_task, i) for i in (1, 2, 3)}
            blocks_a2_by_ch = {
                i: [b.block_id for b in get_chapter_blocks(eng_a2, scen_a_task, i)]
                for i in (1, 2, 3)
            }
        finally:
            eng_a2.dispose()
        dups_a2 = _inspect_db_duplicates(scen_a_db, scen_a_task)

        assert rows_a2["tasks"] == 3
        assert all(v == 0 for v in dups_a2.values()), f"Scenario A 存在重复行: {dups_a2}"
        assert all(
            final_a_tasks[i] is not None
            and final_a_tasks[i]["status"] in ("COMPLETED", "COMPLETED_DEGRADED")
            and all(len(final_a_tasks[i][k]) == 64 for k in ("key_parse", "key_gen", "key_eval", "key_agg"))
            for i in (1, 2, 3)
        )

        scenarios.append(
            {
                "scenario_id": "scenario_a_kill_after_gen",
                "description": "PROBE_FAULT_POINT=ch2:after_gen -> TerminateProcess -> Resume",
                "passed": True,
                "mid_crash_ch2_status": mid_ch2["status"],
                "resume_ch2_cache_hits": ch_map_a2[2]["cache_hits"],
                "rows_final": rows_a2,
                "duplicates": dups_a2,
                "summary": "Ch1 命中 COMPLETED_CACHED；Ch2 仅重算 eval+agg；Ch3 全量完成且 0 重复行",
                "elapsed_ms": round((time.perf_counter() - t_a0) * 1000, 2),
            }
        )

        # ------------------------------------------------------------------
        # Scenario B: ch2:after_eval 进程强杀 -> 续跑验证 Ch2 仅补跑 Track 2 (agg)
        # ------------------------------------------------------------------
        t_b0 = time.perf_counter()
        scen_b_db = root_dir / "scen_b.db"
        scen_b_url = f"sqlite:///{scen_b_db.resolve().as_posix()}"
        scen_b_gcemb = root_dir / "scen_b_gcemb.json"
        scen_b_task = "fault_scen_b"

        cmd_b1 = _base_cmd(
            target_epub,
            scen_b_task,
            chapters,
            scen_b_url,
            scen_b_gcemb,
            root_dir / "scen_b_pass1.md",
        )
        rc_b1, _out_b1 = _spawn_until_fault_hook(
            cmd_b1,
            _clean_env({"PROBE_FAULT_POINT": "ch2:after_eval", "PROBE_FAULT_MODE": "hang"}),
            "[FAULT_HOOK] READY ch2:after_eval",
            timeout_sec=timeout_sec,
        )

        eng_b = build_engine(scen_b_url)
        try:
            init_db(eng_b)
            b_mid1 = get_chapter_task(eng_b, scen_b_task, 1)
            b_mid2 = get_chapter_task(eng_b, scen_b_task, 2)
            b_mid3 = get_chapter_task(eng_b, scen_b_task, 3)
        finally:
            eng_b.dispose()

        assert rc_b1 != 0
        assert b_mid1 is not None and b_mid1["key_agg"] != ""
        assert b_mid2 is not None and b_mid2["key_parse"] != "" and b_mid2["key_gen"] != ""
        assert b_mid2["key_eval"] != "" and b_mid2["key_agg"] == ""
        assert b_mid3 is None

        cmd_b2 = _base_cmd(
            target_epub,
            scen_b_task,
            chapters,
            scen_b_url,
            scen_b_gcemb,
            root_dir / "scen_b_resume.md",
        )
        rc_b2, out_b2 = _run_stage3_subprocess(cmd_b2, _clean_env(), timeout_sec=timeout_sec)
        assert rc_b2 == 0, f"Scenario B 续跑失败 rc={rc_b2}:\n{out_b2}"
        rep_b2 = json.loads((root_dir / "scen_b_resume.json").read_text(encoding="utf-8"))
        ch_map_b2 = {c["chapter_no"]: c for c in rep_b2["chapter_metrics"]}

        assert ch_map_b2[1]["cache_hits"] == {"parse": True, "gen": True, "eval": True, "agg": True}
        assert ch_map_b2[2]["cache_hits"] == {"parse": True, "gen": True, "eval": True, "agg": False}
        assert ch_map_b2[3]["status"] in ("COMPLETED", "COMPLETED_DEGRADED")

        eng_b2 = build_engine(scen_b_url)
        try:
            rows_b2 = count_table_rows(eng_b2, scen_b_task)
        finally:
            eng_b2.dispose()
        dups_b2 = _inspect_db_duplicates(scen_b_db, scen_b_task)
        assert rows_b2["tasks"] == 3 and all(v == 0 for v in dups_b2.values())

        scenarios.append(
            {
                "scenario_id": "scenario_b_kill_after_eval",
                "description": "PROBE_FAULT_POINT=ch2:after_eval -> TerminateProcess -> Resume",
                "passed": True,
                "mid_crash_ch2_status": b_mid2["status"],
                "resume_ch2_cache_hits": ch_map_b2[2]["cache_hits"],
                "rows_final": rows_b2,
                "duplicates": dups_b2,
                "summary": "Ch1 SKIP_ALL；Ch2 命中 parse/gen/eval 并仅补跑 Track 2 (agg)；Ch3 全量完成且 0 重复行",
                "elapsed_ms": round((time.perf_counter() - t_b0) * 1000, 2),
            }
        )

        # ------------------------------------------------------------------
        # Scenario C: Scenario A 任务三刷全命中 SKIP_ALL（0 LLM + 0 HTTP + 行数严格相等）
        # ------------------------------------------------------------------
        t_c0 = time.perf_counter()
        cmd_c = _base_cmd(
            target_epub,
            scen_a_task,
            chapters,
            scen_a_url,
            scen_a_gcemb,
            root_dir / "scen_c_skip.md",
        )
        rc_c, out_c = _run_stage3_subprocess(cmd_c, _clean_env(), timeout_sec=timeout_sec)
        assert rc_c == 0, f"Scenario C 执行失败 rc={rc_c}:\n{out_c}"
        rep_c = json.loads((root_dir / "scen_c_skip.json").read_text(encoding="utf-8"))

        for cm in rep_c["chapter_metrics"]:
            assert cm["status"] == "COMPLETED_CACHED"
            assert cm["cache_hits"] == {"parse": True, "gen": True, "eval": True, "agg": True}
        assert rep_c["token_usage_summary"]["total_calls"] == 0
        assert rep_c["telemetry_summary"]["total_requests"] == 0

        eng_c = build_engine(scen_a_url)
        try:
            rows_c = count_table_rows(eng_c, scen_a_task)
        finally:
            eng_c.dispose()
        assert rows_c == rows_a2, f"Scenario C 行数变化: {rows_c} != {rows_a2}"

        scenarios.append(
            {
                "scenario_id": "scenario_c_full_cache_skip",
                "description": "3rd pass on Scenario A task -> SKIP_ALL",
                "passed": True,
                "rows_final": rows_c,
                "summary": "Ch1–Ch3 全部 COMPLETED_CACHED (True/True/True/True)，0 LLM + 0 HTTP，三表行数完全一致",
                "elapsed_ms": round((time.perf_counter() - t_c0) * 1000, 2),
            }
        )

        # ------------------------------------------------------------------
        # Scenario D: 修改 agg_prompt_version -> parse/gen/eval 全命中，仅重算 Track 2
        # ------------------------------------------------------------------
        t_d0 = time.perf_counter()
        cmd_d = _base_cmd(
            target_epub,
            scen_a_task,
            chapters,
            scen_a_url,
            scen_a_gcemb,
            root_dir / "scen_d_agg_bump.md",
            agg_prompt_version="agg-v2-refresh",
        )
        rc_d, out_d = _run_stage3_subprocess(cmd_d, _clean_env(), timeout_sec=timeout_sec)
        assert rc_d == 0, f"Scenario D 执行失败 rc={rc_d}:\n{out_d}"
        rep_d = json.loads((root_dir / "scen_d_agg_bump.json").read_text(encoding="utf-8"))

        for cm in rep_d["chapter_metrics"]:
            assert cm["cache_hits"] == {
                "parse": True,
                "gen": True,
                "eval": True,
                "agg": False,
            }, f"Scenario D 预期仅 agg=False，实际 {cm['cache_hits']}"

        eng_d = build_engine(scen_a_url)
        try:
            rows_d = count_table_rows(eng_d, scen_a_task)
            post_d_tasks = {i: get_chapter_task(eng_d, scen_a_task, i) for i in (1, 2, 3)}
            blocks_d_by_ch = {
                i: [b.block_id for b in get_chapter_blocks(eng_d, scen_a_task, i)]
                for i in (1, 2, 3)
            }
        finally:
            eng_d.dispose()
        dups_d = _inspect_db_duplicates(scen_a_db, scen_a_task)

        for i in (1, 2, 3):
            pre_t = final_a_tasks[i]
            post_t = post_d_tasks[i]
            assert pre_t is not None and post_t is not None
            assert post_t["key_parse"] == pre_t["key_parse"]
            assert post_t["key_gen"] == pre_t["key_gen"]
            assert post_t["key_eval"] == pre_t["key_eval"]
            assert post_t["key_agg"] != pre_t["key_agg"]
            assert blocks_d_by_ch[i] == blocks_a2_by_ch[i]

        assert rows_d["blocks"] == rows_a2["blocks"]
        assert rows_d["tasks"] == rows_a2["tasks"]
        assert all(v == 0 for v in dups_d.values()), f"Scenario D 存在重复行: {dups_d}"

        scenarios.append(
            {
                "scenario_id": "scenario_d_incremental_agg_bump",
                "description": "--agg-prompt-version agg-v2-refresh incremental rerun",
                "passed": True,
                "rows_final": rows_d,
                "duplicates": dups_d,
                "summary": "Ch1–Ch3 parse/gen/eval 全命中且哈希与 blocks 不变，仅重算 key_agg 并幂等替换 critique_cards（0 重复）",
                "elapsed_ms": round((time.perf_counter() - t_d0) * 1000, 2),
            }
        )

        return {
            "all_passed": all(s["passed"] for s in scenarios),
            "scenarios": scenarios,
            "total_elapsed_ms": round((time.perf_counter() - t0_suite) * 1000, 2),
        }
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


def _render_fault_markdown(res: dict[str, Any]) -> str:
    lines = [
        "# 阶段三进程强杀断点续跑与增量重算验收报告",
        "",
        f"- **总体通过 (`all_passed`)**：`{res['all_passed']}` | **总耗时**：`{res['total_elapsed_ms']} ms`",
        "",
        "| 场景 ID | 说明 | 通过 | 核验摘要 | 耗时 (ms) |",
        "| :--- | :--- | :---: | :--- | ---: |",
    ]
    for s in res["scenarios"]:
        lines.append(
            f"| `{s['scenario_id']}` | {s['description']} | {s['passed']} | {s['summary']} | {s['elapsed_ms']} |"
        )
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description="运行阶段三子进程强杀与四级缓存增量续跑验收套件")
    ap.add_argument(
        "--file",
        type=Path,
        default=BASE_DIR / "corpus" / "wealth_of_nations.epub",
    )
    ap.add_argument("--chapters", default="1,2,3")
    ap.add_argument("--timeout-sec", type=float, default=45.0)
    ap.add_argument("--out-md", type=Path, default=None)
    ap.add_argument("--out-json", type=Path, default=None)
    args = ap.parse_args()

    res = run_fault_resume_suite(
        epub_path=args.file,
        chapters=args.chapters,
        timeout_sec=args.timeout_sec,
    )
    if args.out_md is not None:
        args.out_md.parent.mkdir(parents=True, exist_ok=True)
        args.out_md.write_text(_render_fault_markdown(res), encoding="utf-8")
    if args.out_json is not None:
        args.out_json.parent.mkdir(parents=True, exist_ok=True)
        args.out_json.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")

    print(json.dumps(res, ensure_ascii=False, indent=2))
    if not res["all_passed"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
