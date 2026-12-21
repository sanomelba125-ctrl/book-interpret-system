# 图书层级化解读与质量核验系统 · Python 技术探针工程 (`probe_engine`)

本目录为《基于 LangGraph 的图书层级化解读与质量核验系统设计与实现》的 Python AI 预编译与核验引擎工程，覆盖 **Stage 1–4** 全链路验证：

- **Stage 1（解析与检索底座）**：EPUB/TXT 四级结构解析（书—章—节—段 `para_id`）、`Keyfacts` 核心事实抽取与坐标绑定、`ChromaDB` 向量检索与 `bge-m3` 显存/延迟基准、SQLite/MySQL 幂等落库。
- **Stage 2（双源生成与 Track 1 闭环质检）**：`GCEMB` 轻量全局概念表、`BOOK_CONTENT` / `EXTERNAL_EXTENSION` 严格双源隔离、`Track 1` 忠实度与完整性二分图对齐评估（简洁度仅作观测）、坐标级定点重写 Diff 与 `<=100` 字短引文降级、合成扰动对抗评测（30 条样本）。
- **Stage 3（Track 2 外部批判核验与强杀断点续跑）**：`ArgumentSkeleton` 扁平论证骨架抽取、Wikipedia（中/英）+ OpenAlex + Crossref（429 自动降级）双语检索、Python 固化 `https://` URL 与无证据防误判降级护栏、四级 SHA-256 增量缓存（`Key_parse -> Key_gen -> Key_eval -> Key_agg`）及子进程 `TerminateProcess` 强杀断点续跑验收。
- **Stage 4（全链路汇总与验收报告）**：跨阶段遥测聚合（`run_stage4_summary.py`）与端到端实测数据汇总。

---

## 1. 目录结构

```text
probe_engine/
├── api/                       # FastAPI 内部异步编译服务（仅绑定 loopback 供 Spring Boot 调用）
│   ├── app.py                 # 鉴权（X-Internal-Token）、健康检查与编译/刷新/任务查询路由
│   ├── schemas.py             # 请求/响应 Pydantic v2 契约
│   └── worker.py              # 延迟初始化线程池调度、每书/每任务互斥锁与协同关闭
├── core/                      # 基础配置、Pydantic v2 契约、LLM 容错客户端、四级哈希、ORM 持久层
│   ├── config.py
│   ├── db.py
│   ├── hash_cache.py
│   ├── llm_client.py
│   └── schemas.py
├── pipeline/                  # 核心编译与核验流水线
│   ├── parser.py              # EPUB / TXT 四级解析与 Key_parse 幂等入库
│   ├── keyfacts.py            # 小节核心事实（Keyfacts）提取与短引文回填
│   ├── retriever.py           # ChromaDB 向量存储与 local_hash / API / RTX 4050 嵌入路由
│   ├── track1_eval.py         # 第一轨对内质检、坐标级定点重写与短引文降级
│   ├── critic_verify.py       # 第二轨对外批判核验、外部 API 检索与 URL 防编造护栏
│   ├── graph_chapter.py       # 单章 LangGraph 闭环子图与四级断点缓存节点
│   └── graph_book.py          # 全书外层编排图与 GCEMB 跨章演进
├── eval/                      # 专项评测、容错验收与 Phase 4 端到端基准套件
│   ├── benchmark_api_latency.py      # Phase 4 只读分发 API 多并发延迟基准与 SVG 绘图
│   ├── benchmark_embedding.py        # 向量检索（BM25 / local_hash / API）与 RTX 4050 显存基准
│   ├── fault_resume_test.py          # 4 场景子进程强杀（TerminateProcess）与增量重算套件
│   ├── phase4_blackbox_suite.py      # Phase 4 BB-01~BB-16 端到端黑盒验收套件
│   ├── probe_sensenova.py            # SenseNova 网关连通性与流式探针
│   ├── run_phase4_corpus_compile.py  # Phase 4 语料编译编排与版权不变量校验脚本
│   ├── run_phase4_master_report.py   # Phase 4 主评测报告聚合与 MySQL 全库不变量审计
│   └── synth_perturb.py              # 30 条合成扰动对抗评测与重写 Diff 演示
├── sql/
│   ├── schema_mysql8.sql             # MySQL 8.0 基础建表脚本（与 Flyway V1–V4 对齐）
│   └── schema_mysql8_phase2.sql      # MySQL 8.0 Phase 2 增量建表与审计索引脚本
├── tests/                     # Pytest 自动化测试集（Stage 1–4 / FastAPI / Phase 4）
├── corpus/                    # 开源/公版测试语料（wealth_of_nations 等）
├── data/                      # 本地 SQLite 数据库（probe.db）、ChromaDB 及实测 JSON/MD 报告
├── .env.example               # 环境变量模板（不含真实密钥）
├── requirements.txt           # 生产运行时锁定依赖清单
├── requirements-dev.txt       # 开发与测试锁定依赖清单（pytest）
├── run_stage1.py              # Stage 1 探针入口
├── run_stage2.py              # Stage 2 探针入口
├── run_stage3.py              # Stage 3 探针入口
└── run_stage4_summary.py      # Stage 4 全阶段数据汇总入口
```

---

## 2. 运行环境与 Windows 路径约束

- **推荐纯 ASCII Python 3.12 虚拟环境**：
  - Python：`<venv>\Scripts\python.exe`（或加入 `PATH` 后直接调用 `python`）
  - Pytest：`<venv>\Scripts\pytest.exe`（或 `pytest`）
- **Windows GBK / 非 ASCII 路径避坑说明**：
  - 若工程所在目录包含中文字符，部分原生扩展库（如 C++ 编译层或命令行工具在系统默认 GBK 代码页下读取路径时）在非 ASCII 虚拟环境路径下容易出现编码异常。
  - 建议在纯 ASCII 路径下创建虚拟环境；所有探针脚本、评测脚本与 `pytest` 统一使用该虚拟环境执行。
  - 在 Windows PowerShell 5.1 中不支持 `&&` 与 `||` 运算符，串联命令请使用 `;` 并检查 `$LASTEXITCODE`。

---

## 3. 环境变量配置（`.env`）

1. 在 `probe_engine/` 下由模板复制生成本地配置文件（**切勿将 `.env` 或任何 `sk-` 密钥提交到代码库或日志中**）：
   ```powershell
   Copy-Item 'probe_engine\.env.example' 'probe_engine\.env'
   ```
2. 按需在 `.env` 中配置（均为标准配置项说明，详见 `.env.example`）：
   - **数据库**：默认 `DATABASE_URL=sqlite:///./data/probe.db`（零配置本地 SQLite）。
   - **大模型网关**：`LLM_API_KEY`、`LLM_BASE_URL`、`LLM_STRONG_MODEL`、`LLM_GEN_MODEL`、`LLM_EVAL_MODEL`、`LLM_FALLBACK_MODELS`，以及分阶段思考深度 `LLM_*_REASONING_EFFORT`（`keyfacts`/`gcemb`/`gen`/`eval`/`rewrite`/`claim`/`critic`）。
   - **向量路由**：`EMBEDDING_PROVIDER` 支持 `local_hash`（零外网离线）、`api`（在线 `BAAI/bge-m3`）、`local_rtx4050`（本机显卡测试）。
   - **第二轨检索与版本缓存**：`CRITIC_SEARCH_SOURCES`、`CRITIC_MAX_CLAIMS_PER_CHAPTER`、`OPENALEX_API_KEY`（可选），以及四级缓存版本控制 `PARSER_VERSION`、`GEN_PROMPT_VERSION`、`EVAL_PROMPT_VERSION`、`AGG_PROMPT_VERSION`。

---

## 4. PowerShell 5.1 常用运行命令

以下示例默认在仓库根目录执行（PowerShell 5.1 语法，请将 `python` / `pytest` 替换为你本机虚拟环境中的可执行文件）：

### 4.1 自动化测试（Pytest）

```powershell
pytest -v probe_engine\tests
```

严格将 `XMLParsedAsHTMLWarning` 视为错误以验证解析告警清零：

```powershell
pytest -v -W error::bs4.XMLParsedAsHTMLWarning probe_engine\tests\test_stage1_pipeline.py
```

### 4.2 Stage 1：解析、Keyfacts 与检索底座

```powershell
# 离线模式（local_hash 零外网）
python probe_engine\run_stage1.py --file probe_engine\corpus\wealth_of_nations.epub --chapters 1,2 --mode offline --embedding-provider local_hash

# 在线模式（真实 LLM + 在线 bge-m3 API）
python probe_engine\run_stage1.py --file probe_engine\corpus\wealth_of_nations.epub --chapters 1,2 --mode live --embedding-provider api --report-out probe_engine\data\stage1_live_probe_report.md
```

### 4.3 Stage 2：双源编译、Track 1 闭环重写与扰动评测

```powershell
python probe_engine\run_stage2.py --file probe_engine\corpus\wealth_of_nations.epub --book-id wealth_of_nations --chapters 1,2,3 --mode offline --verify-resume --inject-fault-once --run-perturb --report-out probe_engine\data\stage2_wn_offline_report.md
```

### 4.4 Stage 3：Track 2 外部批判核验与全链路编排

```powershell
# 离线全链路 + 二刷缓存校验 + 8 论断基准 + 4 场景子进程强杀续跑
python probe_engine\run_stage3.py --file probe_engine\corpus\wealth_of_nations.epub --book-id wealth_of_nations --chapters 1,2,3 --mode offline --verify-resume --run-critic-bench --run-fault-test --report-out probe_engine\data\stage3_wn_offline_report.md

# 在线全链路（SenseNova + Wikipedia/OpenAlex/Crossref）
python probe_engine\run_stage3.py --file probe_engine\corpus\wealth_of_nations.epub --book-id wealth_of_nations --chapters 1,2 --mode live --max-claims 3 --verify-resume --run-critic-bench --critic-bench-live-limit 4 --report-out probe_engine\data\stage3_live_probe_report.md
```

### 4.5 独立专项评测与 Stage 4 全阶段汇总

```powershell
# 合成扰动对抗评测（--mode offline | live，支持 --live-limit 8 分层抽样）
python probe_engine\eval\synth_perturb.py --mode offline --out-md probe_engine\data\perturbation_benchmark.md --out-json probe_engine\data\perturbation_benchmark.json

# 子进程强杀（TerminateProcess）断点续跑 4 场景专项测试
python probe_engine\eval\fault_resume_test.py --file probe_engine\corpus\wealth_of_nations.epub --chapters 1,2,3

# Stage 4 全阶段实测数据与数据库不变量汇总
python probe_engine\run_stage4_summary.py --out-md probe_engine\data\STAGE4_MASTER_PROBE_REPORT.md --out-json probe_engine\data\STAGE4_MASTER_PROBE_REPORT.json
```

---

## 5. 从 SQLite 切换至 MySQL 8.0 与 FastAPI 服务部署

`core/db.py` 已针对 SQLite（自动启用 WAL + `busy_timeout=5000`）与 MySQL 8.0（配置连接/读写超时与连接池）实现方言自适应幂等写入（`on_conflict_do_update` / `on_duplicate_key_update`）。

- **MySQL 8.0 DDL 权威来源（Flyway V1–V4）**：生产联调模式下 MySQL 8.0 表结构与审计索引（含 `idx_blocks_book_id`、`idx_cards_book_id`、`idx_diffs_book_id`）由 Java 后端 Flyway 迁移脚本 `V1`–`V4` 统一管理，FastAPI 内部服务（`api/app.py`）仅在 SQLite 方言下自动调用 `init_db()`。
- **离线 SQL 初始化参考**：独立探针验证时也可依次执行 `sql/schema_mysql8.sql` 与 `sql/schema_mysql8_phase2.sql`：
  ```powershell
  mysql -u root -p < probe_engine\sql\schema_mysql8.sql
  mysql -u root -p < probe_engine\sql\schema_mysql8_phase2.sql
  ```
- **FastAPI 内部编译服务 & Phase 4 评测入口**：
  - 启动内部编译服务：`python probe_engine\api\app.py`（默认仅绑定 loopback，写接口与任务查询强制校验 `X-Internal-Token`）。
  - Phase 4 端到端黑盒/延迟/检索/语料编译/主报告脚本：`eval/phase4_blackbox_suite.py`、`eval/benchmark_api_latency.py`、`eval/benchmark_embedding.py --suite phase4`、`eval/run_phase4_corpus_compile.py`、`eval/run_phase4_master_report.py`。
