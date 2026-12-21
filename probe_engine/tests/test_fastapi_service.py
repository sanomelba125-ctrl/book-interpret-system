# -*- coding: utf-8 -*-
"""FastAPI 内部异步服务契约测试：健康脱敏、Token 鉴权、编译/缓存/增量刷新、Diff 落库与 409 互斥。"""
import sys
import threading
import time
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from api.app import create_app
from api.worker import CompileWorker, resolve_source_path, sanitize_error_message
from core.config import BASE_DIR, ProbeSettings
from core.db import (
    build_engine,
    get_book,
    get_book_chapters,
    get_chapter_block_diffs,
    get_chapter_blocks,
    get_compile_job,
    init_db,
    upsert_book,
    upsert_compile_job,
)
from core.schemas import CopyrightPolicy
from pipeline.graph_book import run_book_compilation
from pipeline.parser import parse_book


def _poll_until_done(client: TestClient, task_id: str, headers: dict[str, str], timeout_sec: float = 30.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_sec
    last_payload: dict[str, Any] = {}
    while time.monotonic() < deadline:
        resp = client.get(f"/internal/v1/tasks/{task_id}", headers=headers)
        assert resp.status_code == 200, resp.text
        last_payload = resp.json()
        if last_payload["status"] in ("COMPLETED", "COMPLETED_DEGRADED", "FAILED"):
            return last_payload
        time.sleep(0.05)
    raise AssertionError(f"Task {task_id} did not finish within {timeout_sec}s: {last_payload}")


def test_fastapi_health_redaction_and_token_auth(tmp_path: Path) -> None:
    db_url = f"sqlite:///{(tmp_path / 'api_auth.db').as_posix()}"
    secret_token = "unit-test-internal-token-xyz"
    settings = ProbeSettings(
        database_url=db_url,
        internal_api_token=secret_token,
        llm_api_key="sk-fake-secret-do-not-leak-123456",
    )
    engine = build_engine(db_url)
    app = create_app(engine=engine, settings=settings, gcemb_dir=tmp_path)
    try:
        with TestClient(app) as client:
            health = client.get("/internal/v1/health")
            assert health.status_code == 200
            body = health.json()
            assert body["status"] == "ok"
            assert body["db_dialect"] == "sqlite"
            assert body["db_ok"] is True
            assert body["llm_configured"] is True
            raw_text = health.text
            assert secret_token not in raw_text
            assert "sk-fake-secret" not in raw_text
            assert "sqlite:///" not in raw_text

            # 缺失或错误 Token 均返回 401
            assert client.get("/internal/v1/tasks/nonexistent").status_code == 401
            assert (
                client.get(
                    "/internal/v1/tasks/nonexistent",
                    headers={"X-Internal-Token": "wrong-token"},
                ).status_code
                == 401
            )
            assert (
                client.post(
                    "/internal/v1/compile/book",
                    json={
                        "book_id": "bk1",
                        "source_path": str(BASE_DIR / "corpus" / "wealth_of_nations.epub"),
                    },
                ).status_code
                == 401
            )

            headers = {"X-Internal-Token": secret_token}
            assert client.get("/internal/v1/tasks/nonexistent", headers=headers).status_code == 404

            # 非法文件与不支持格式返回 400
            assert (
                client.post(
                    "/internal/v1/compile/book",
                    headers=headers,
                    json={"book_id": "bk1", "source_path": str(tmp_path / "missing.epub")},
                ).status_code
                == 400
            )
            bad_file = tmp_path / "virus.exe"
            bad_file.write_bytes(b"MZ")
            assert (
                client.post(
                    "/internal/v1/compile/book",
                    headers=headers,
                    json={"book_id": "bk1", "source_path": str(bad_file)},
                ).status_code
                == 400
            )
            # 非 ASCII X-Internal-Token 必须返回 401（而非 compare_digest TypeError 500）
            # 使用 latin-1 原始字节发送，模拟 Starlette 解码出的非 ASCII Header 字符串
            assert (
                client.get(
                    "/internal/v1/tasks/nonexistent",
                    headers=[(b"x-internal-token", "tok-é".encode("latin-1"))],
                ).status_code
                == 401
            )
            # 路径穿越与越界绝对路径必须返回 400
            for bad_path in (
                "../../Windows/win.ini",
                "../core/config.py",
                str((BASE_DIR / "core" / "config.py").resolve()),
                str((tmp_path / "outside.epub").resolve()),
            ):
                assert (
                    client.post(
                        "/internal/v1/compile/book",
                        headers=headers,
                        json={"book_id": "bk1", "source_path": bad_path},
                    ).status_code
                    == 400
                ), f"Expected 400 for {bad_path}"
    finally:
        engine.dispose()


def test_fastapi_fail_closed_503_and_allow_insecure_opt_in(tmp_path: Path) -> None:
    db_url = f"sqlite:///{(tmp_path / 'api_503.db').as_posix()}"
    settings_closed = ProbeSettings(
        database_url=db_url,
        internal_api_token="",
        allow_insecure_no_token=False,
    )
    engine = build_engine(db_url)
    app_closed = create_app(engine=engine, settings=settings_closed, gcemb_dir=tmp_path)
    # 延迟线程池：进入 lifespan 前不应创建 ThreadPoolExecutor
    assert app_closed.state.worker._executor is None
    try:
        with TestClient(app_closed) as client:
            assert app_closed.state.worker._executor is not None
            assert client.get("/internal/v1/health").status_code == 200
            assert client.get("/internal/v1/tasks/t1").status_code == 503
            assert (
                client.post(
                    "/internal/v1/compile/book",
                    json={"book_id": "bk1", "source_path": "wealth_of_nations.epub"},
                ).status_code
                == 503
            )

        settings_open = ProbeSettings(
            database_url=db_url,
            internal_api_token="   ",
            allow_insecure_no_token=True,
        )
        app_open = create_app(engine=engine, settings=settings_open, gcemb_dir=tmp_path)
        with TestClient(app_open) as client_open:
            assert client_open.get("/internal/v1/tasks/missing").status_code == 404
    finally:
        engine.dispose()


def test_resolve_source_path_and_sanitize_error_message(tmp_path: Path) -> None:
    uploads = tmp_path / "uploads"
    nested = uploads / "sub"
    nested.mkdir(parents=True)
    book_file = nested / "demo.txt"
    book_file.write_text("Chapter 1\nHello world.", encoding="utf-8")
    outside = tmp_path / "secret.txt"
    outside.write_text("secret", encoding="utf-8")

    # 允许白名单内相对路径与 corpus 文件
    assert resolve_source_path("sub/demo.txt", allowed_roots=[uploads]) == book_file.resolve()
    assert (
        resolve_source_path("wealth_of_nations.epub", allowed_roots=[uploads, BASE_DIR / "corpus"])
        == (BASE_DIR / "corpus" / "wealth_of_nations.epub").resolve()
    )
    for bad in ("../secret.txt", str(outside), "sub/\x00demo.txt", "sub/evil.exe"):
        try:
            resolve_source_path(bad, allowed_roots=[uploads])
        except ValueError:
            pass
        else:
            raise AssertionError(f"Expected ValueError for {bad!r}")

    raw_err = (
        "Failed sk-abcdefgh1234 ghp_1234567890abcd github_pat_1234567890abcd "
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.signature "
        "password=mysecret pwd=abc token=xyz123 X-Internal-Token: tok999 "
        r"mysql+pymysql://root:pass123@127.0.0.1:3306/db C:\Users\alice\secret.txt "
        "D:/books/sample.epub https://en.wikipedia.org/wiki/Division_of_labour"
    )
    cleaned = sanitize_error_message(raw_err)
    for leak in (
        "sk-abcdefgh1234",
        "ghp_1234567890abcd",
        "github_pat_1234567890abcd",
        "eyJhbGciOiJIUzI1NiJ9",
        "mysecret",
        "pwd=abc",
        "xyz123",
        "tok999",
        "pass123",
        r"C:\Users\alice\secret.txt",
        "D:/books/sample.epub",
    ):
        assert leak not in cleaned, f"Leaked sensitive substring {leak!r} in {cleaned!r}"
    assert "https://en.wikipedia.org/wiki/Division_of_labour" in cleaned


def test_fastapi_startup_reconciles_stale_jobs_and_ch2_refresh_preserves_gcemb(
    tmp_path: Path, monkeypatch
) -> None:
    import api.worker as worker_mod

    wn_epub = BASE_DIR / "corpus" / "wealth_of_nations.epub"
    db_url = f"sqlite:///{(tmp_path / 'api_ch2.db').as_posix()}"
    token = "ch2-token-xyz"
    headers = {"X-Internal-Token": token}
    evict_calls: list[tuple[str, str | None]] = []

    class _DummyResp:
        status_code = 200

    class _DummyClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def __enter__(self) -> "_DummyClient":
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def post(self, url: str, headers: dict[str, str] | None = None) -> _DummyResp:
            evict_calls.append((url, (headers or {}).get("X-Internal-Token")))
            return _DummyResp()

    monkeypatch.setattr(worker_mod.httpx, "Client", _DummyClient)

    # 预埋两条遗留任务，验证 lifespan 启动自动收敛为 FAILED
    engine = build_engine(db_url)
    init_db(engine)
    upsert_compile_job(engine, task_id="stale_q", book_id="bk_s", status="QUEUED")
    upsert_compile_job(engine, task_id="stale_r", book_id="bk_s", status="RUNNING")

    progress_snapshots: list[int] = []
    orig_compile = worker_mod.run_book_compilation

    def _track_progress(*args: Any, **kwargs: Any) -> dict[str, Any]:
        orig_cb = kwargs.get("on_chapter_done")

        def _wrapped_cb(res: dict[str, Any], done_count: int, total_count: int) -> None:
            if orig_cb is not None:
                orig_cb(res, done_count, total_count)
            job_now = get_compile_job(engine, kwargs["task_id"])
            if job_now is not None:
                progress_snapshots.append(job_now["completed_chapters"])

        kwargs["on_chapter_done"] = _wrapped_cb
        return orig_compile(*args, **kwargs)

    monkeypatch.setattr(worker_mod, "run_book_compilation", _track_progress)

    settings = ProbeSettings(
        database_url=db_url,
        internal_api_token=token,
        llm_api_key="",
        java_callback_base_url="http://127.0.0.1:18080",
    )
    app = create_app(engine=engine, settings=settings, gcemb_dir=tmp_path)
    try:
        with TestClient(app) as client:
            for tid in ("stale_q", "stale_r"):
                stale = get_compile_job(engine, tid)
                assert stale is not None
                assert stale["status"] == "FAILED"
                assert "restart" in (stale["error_message"] or "").lower()

            # 1. 整书前两章编译（使用相对路径 wealth_of_nations.epub）
            r1 = client.post(
                "/internal/v1/compile/book",
                headers=headers,
                json={
                    "task_id": "task_ch2_parent",
                    "book_id": "wn_ch2",
                    "source_path": "wealth_of_nations.epub",
                    "copyright_policy": "PUBLIC_DOMAIN",
                    "chapters": [1, 2],
                    "mode": "offline",
                    "enable_track2": True,
                },
            )
            assert r1.status_code == 202, r1.text
            st1 = _poll_until_done(client, "task_ch2_parent", headers)
            assert st1["status"] == "COMPLETED"
            assert st1["job_type"] == "BOOK_COMPILE"
            assert st1["total_chapters"] == 2
            assert st1["completed_chapters"] == 2
            assert progress_snapshots == [1, 2]
            assert any(
                url == "http://127.0.0.1:18080/internal/v1/cache/evict/wn_ch2"
                and tok == token
                for url, tok in evict_calls
            )

            ch2_before = next(c for c in st1["chapters"] if c["chapter_no"] == 2)
            blocks_before = get_chapter_blocks(engine, "task_ch2_parent", 2)
            links_before = [
                (rl.target_chapter_no, rl.target_para_id)
                for blk in blocks_before
                for rl in blk.recall_links
            ]
            assert links_before, "Chapter 2 should have cross-chapter recall_links to chapter 1"

            # 2. 跨书复用 task_id 必须返回 409
            r_cross = client.post(
                "/internal/v1/compile/book",
                headers=headers,
                json={
                    "task_id": "task_ch2_parent",
                    "book_id": "other_book",
                    "source_path": str(wn_epub),
                    "chapters": [1],
                    "mode": "offline",
                },
            )
            assert r_cross.status_code == 409

            # 3. 不存在的 chapter_no 刷新必须返回 400（且不得破坏父 BOOK_COMPILE 记录）
            r_bad_chap = client.post(
                "/internal/v1/compile/chapter/refresh",
                headers=headers,
                json={
                    "task_id": "task_ch2_parent",
                    "book_id": "wn_ch2",
                    "source_path": str(wn_epub),
                    "chapter_no": 999,
                    "copyright_policy": "PUBLIC_DOMAIN",
                    "mode": "offline",
                },
            )
            assert r_bad_chap.status_code == 400
            parent_after_bad = get_compile_job(engine, "task_ch2_parent")
            assert parent_after_bad is not None
            assert parent_after_bad["status"] == "COMPLETED"
            assert parent_after_bad["total_chapters"] == 2

            # 4. 模拟管理员修改元数据（保持同版权策略 PUBLIC_DOMAIN），再刷新第 2 章（agg-v2）
            upsert_book(
                engine,
                book_id="wn_ch2",
                title="Admin Edited Title",
                author="Admin Author",
                copyright_policy=CopyrightPolicy.PUBLIC_DOMAIN,
                source_path="/admin/kept.epub",
                total_chapters=2,
            )
            r_ref = client.post(
                "/internal/v1/compile/chapter/refresh",
                headers=headers,
                json={
                    "task_id": "task_ch2_parent",
                    "book_id": "wn_ch2",
                    "source_path": str(wn_epub),
                    "chapter_no": 2,
                    "copyright_policy": "PUBLIC_DOMAIN",
                    "mode": "offline",
                    "enable_track2": True,
                    "agg_prompt_version": "agg-v2",
                },
            )
            assert r_ref.status_code == 202, r_ref.text
            st_ref = _poll_until_done(client, "task_ch2_parent", headers)
            assert st_ref["status"] == "COMPLETED"
            # 父任务元数据不被 CHAPTER_REFRESH 覆盖
            assert st_ref["job_type"] == "BOOK_COMPILE"
            assert st_ref["total_chapters"] == 2
            assert st_ref["completed_chapters"] == 2
            assert st_ref["agg_prompt_version"] == "agg-v2"

            # GCEMB 继承：同策略下 key_gen/key_eval 命中不变，仅 key_agg 变化，且跨章 recall_links 保留
            ch2_after = next(c for c in st_ref["chapters"] if c["chapter_no"] == 2)
            assert ch2_after["key_parse"] == ch2_before["key_parse"]
            assert ch2_after["key_gen"] == ch2_before["key_gen"]
            assert ch2_after["key_eval"] == ch2_before["key_eval"]
            assert ch2_after["key_agg"] != ch2_before["key_agg"]

            blocks_after = get_chapter_blocks(engine, "task_ch2_parent", 2)
            links_after = [
                (rl.target_chapter_no, rl.target_para_id)
                for blk in blocks_after
                for rl in blk.recall_links
            ]
            assert links_after == links_before

            # 4b. 模拟管理员将版权策略降级为 RESTRICTED_SANDBOX，再刷新第 2 章：策略不可回滚且 key_gen 必须失效重算（P0-2）
            upsert_book(
                engine,
                book_id="wn_ch2",
                title="Admin Edited Title",
                author="Admin Author",
                copyright_policy=CopyrightPolicy.RESTRICTED_SANDBOX,
                source_path="/admin/kept.epub",
                total_chapters=2,
            )
            r_ref_sb = client.post(
                "/internal/v1/compile/chapter/refresh",
                headers=headers,
                json={
                    "task_id": "task_ch2_parent",
                    "book_id": "wn_ch2",
                    "source_path": str(wn_epub),
                    "chapter_no": 2,
                    "copyright_policy": "PUBLIC_DOMAIN",
                    "mode": "offline",
                    "enable_track2": True,
                    "agg_prompt_version": "agg-v2",
                },
            )
            assert r_ref_sb.status_code == 202, r_ref_sb.text
            st_ref_sb = _poll_until_done(client, "task_ch2_parent", headers)
            assert st_ref_sb["status"] == "COMPLETED"
            ch2_sb = next(c for c in st_ref_sb["chapters"] if c["chapter_no"] == 2)
            assert ch2_sb["key_parse"] == ch2_before["key_parse"]
            assert ch2_sb["key_gen"] != ch2_before["key_gen"]

            # 管理员修改的版权策略与元数据未被回滚
            book_row = get_book(engine, "wn_ch2")
            assert book_row is not None
            assert book_row["copyright_policy"] == CopyrightPolicy.RESTRICTED_SANDBOX.value
            assert book_row["title"] == "Admin Edited Title"
            assert book_row["author"] == "Admin Author"
            assert book_row["source_path"] == "/admin/kept.epub"

            # 5. 新书（book_chapters 尚未入库）请求不存在章节 -> FAILED
            r_unparsed_bad = client.post(
                "/internal/v1/compile/chapter/refresh",
                headers=headers,
                json={
                    "task_id": "task_bad_chap_fresh",
                    "book_id": "wn_fresh_bad",
                    "source_path": str(wn_epub),
                    "chapter_no": 999,
                    "copyright_policy": "PUBLIC_DOMAIN",
                    "mode": "offline",
                },
            )
            assert r_unparsed_bad.status_code == 202
            st_bad = _poll_until_done(client, "task_bad_chap_fresh", headers)
            assert st_bad["status"] == "FAILED"
            assert "not found" in (st_bad["error_message"] or "").lower()

            # 6. 任务结束后锁表已回收，避免无界泄漏
            assert len(app.state.worker._named_locks) == 0
    finally:
        engine.dispose()


def test_fastapi_compile_cache_hit_and_incremental_agg_refresh(tmp_path: Path, monkeypatch) -> None:
    import api.worker as worker_mod

    wn_epub = BASE_DIR / "corpus" / "wealth_of_nations.epub"
    db_url = f"sqlite:///{(tmp_path / 'api_compile.db').as_posix()}"
    token = "compile-token-456"
    headers = {"X-Internal-Token": token}
    settings = ProbeSettings(
        database_url=db_url,
        internal_api_token=token,
        llm_api_key="",
    )
    observed_statuses: list[str] = []
    orig_compile = worker_mod.run_book_compilation

    def _spy_compile(*args: Any, **kwargs: Any) -> dict[str, Any]:
        res = orig_compile(*args, **kwargs)
        observed_statuses.extend(str(c.get("status")) for c in res.get("chapters") or [])
        return res

    monkeypatch.setattr(worker_mod, "run_book_compilation", _spy_compile)

    engine = build_engine(db_url)
    app = create_app(engine=engine, settings=settings, gcemb_dir=tmp_path)
    try:
        with TestClient(app) as client:
            # 1. 首次整书单章离线编译
            r1 = client.post(
                "/internal/v1/compile/book",
                headers=headers,
                json={
                    "task_id": "api_task_wn_1",
                    "book_id": "wn_api",
                    "source_path": str(wn_epub),
                    "copyright_policy": "PUBLIC_DOMAIN",
                    "chapters": [1],
                    "mode": "offline",
                    "enable_track2": True,
                },
            )
            assert r1.status_code == 202, r1.text
            assert r1.json()["job_type"] == "BOOK_COMPILE"

            st1 = _poll_until_done(client, "api_task_wn_1", headers)
            assert st1["status"] == "COMPLETED"
            assert st1["completed_chapters"] == 1
            ch1 = st1["chapters"][0]
            assert ch1["chapter_no"] == 1
            assert ch1["status"] == "COMPLETED"
            assert len(ch1["key_parse"]) == 64
            assert len(ch1["key_agg"]) == 64
            assert "metrics" in st1 and st1["metrics"]["degraded_chapters"] == 0
            assert observed_statuses[-1] == "COMPLETED"

            # 验证 book_chapters 自动入库
            book_chaps = get_book_chapters(engine, "wn_api")
            assert len(book_chaps) >= 1
            assert book_chaps[0]["chapter_no"] == 1
            assert book_chaps[0]["para_count"] > 0

            # 2. 二次调用同 task_id 命中全缓存（DB 保持 COMPLETED，运行时状态为 COMPLETED_CACHED）
            r2 = client.post(
                "/internal/v1/compile/book",
                headers=headers,
                json={
                    "task_id": "api_task_wn_1",
                    "book_id": "wn_api",
                    "source_path": str(wn_epub),
                    "copyright_policy": "PUBLIC_DOMAIN",
                    "chapters": [1],
                    "mode": "offline",
                    "enable_track2": True,
                },
            )
            assert r2.status_code == 202
            st2 = _poll_until_done(client, "api_task_wn_1", headers)
            assert st2["status"] == "COMPLETED"
            assert st2["chapters"][0]["status"] == "COMPLETED"
            assert st2["chapters"][0]["key_agg"] == ch1["key_agg"]
            assert st2["chapters"][0]["elapsed_ms"] == ch1["elapsed_ms"]
            assert observed_statuses[-1] == "COMPLETED_CACHED"

            # 3. 单章增量刷新 agg_prompt_version="agg-v2"：前三键不变，仅 key_agg 演化
            r3 = client.post(
                "/internal/v1/compile/chapter/refresh",
                headers=headers,
                json={
                    "task_id": "api_task_wn_1",
                    "book_id": "wn_api",
                    "source_path": str(wn_epub),
                    "chapter_no": 1,
                    "copyright_policy": "PUBLIC_DOMAIN",
                    "mode": "offline",
                    "enable_track2": True,
                    "agg_prompt_version": "agg-v2",
                },
            )
            assert r3.status_code == 202, r3.text
            assert r3.json()["job_type"] == "CHAPTER_REFRESH"
            assert r3.json()["chapter_no"] == 1

            st3 = _poll_until_done(client, "api_task_wn_1", headers)
            assert st3["status"] == "COMPLETED"
            assert st3["agg_prompt_version"] == "agg-v2"
            ch3 = st3["chapters"][0]
            assert ch3["key_parse"] == ch1["key_parse"]
            assert ch3["key_gen"] == ch1["key_gen"]
            assert ch3["key_eval"] == ch1["key_eval"]
            assert ch3["key_agg"] != ch1["key_agg"]
    finally:
        engine.dispose()


def test_persist_eval_writes_block_rewrite_diffs(tmp_path: Path) -> None:
    wn_epub = BASE_DIR / "corpus" / "wealth_of_nations.epub"
    db_url = f"sqlite:///{(tmp_path / 'diff_hook.db').as_posix()}"
    settings = ProbeSettings(database_url=db_url)
    engine = build_engine(db_url)
    try:
        init_db(engine)
        parsed = parse_book(wn_epub, book_id="wn_diff")
        res = run_book_compilation(
            parsed_book=parsed,
            engine=engine,
            settings=settings,
            task_id="task_diff_chk",
            copyright_policy=CopyrightPolicy.PUBLIC_DOMAIN,
            chapters_filter={1},
            mode="offline",
            inject_fault_once=True,
            gcemb_path=tmp_path / "gcemb_diff.json",
            enable_track2=False,
        )
        assert res["all_diffs"], "故障注入应当产生至少一条坐标级重写 Diff"
        persisted = get_chapter_block_diffs(engine, "task_diff_chk", 1)
        assert len(persisted) == len(res["all_diffs"])
        assert persisted[0]["unified_diff"]
        assert persisted[0]["round_no"] >= 1
    finally:
        engine.dispose()


def test_fastapi_book_busy_returns_409(tmp_path: Path, monkeypatch) -> None:
    import api.worker as worker_mod

    wn_epub = BASE_DIR / "corpus" / "wealth_of_nations.epub"
    db_url = f"sqlite:///{(tmp_path / 'api_busy.db').as_posix()}"
    token = "busy-token-789"
    headers = {"X-Internal-Token": token}
    settings = ProbeSettings(database_url=db_url, internal_api_token=token)
    engine = build_engine(db_url)
    app = create_app(engine=engine, settings=settings, gcemb_dir=tmp_path)

    started = threading.Event()
    release = threading.Event()
    orig_compile = worker_mod.run_book_compilation

    def _slow_compile(*args: Any, **kwargs: Any) -> dict[str, Any]:
        started.set()
        release.wait(timeout=10.0)
        return orig_compile(*args, **kwargs)

    monkeypatch.setattr(worker_mod, "run_book_compilation", _slow_compile)

    try:
        with TestClient(app) as client:
            r1 = client.post(
                "/internal/v1/compile/book",
                headers=headers,
                json={
                    "task_id": "busy_task_1",
                    "book_id": "wn_busy",
                    "source_path": str(wn_epub),
                    "chapters": [1],
                    "mode": "offline",
                },
            )
            assert r1.status_code == 202
            assert started.wait(timeout=10.0)

            # 同书并发提交必须被拒绝为 409
            r_conflict = client.post(
                "/internal/v1/compile/book",
                headers=headers,
                json={
                    "task_id": "busy_task_2",
                    "book_id": "wn_busy",
                    "source_path": str(wn_epub),
                    "chapters": [1],
                    "mode": "offline",
                },
            )
            assert r_conflict.status_code == 409

            release.set()
            st = _poll_until_done(client, "busy_task_1", headers)
            assert st["status"] == "COMPLETED"
    finally:
        release.set()
        engine.dispose()
