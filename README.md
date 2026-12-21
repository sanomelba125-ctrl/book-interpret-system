# 基于 LangGraph 的图书层级化解读与质量核验系统

一套采用四端解耦架构的长文本图书层级化解读、双源隔离生成、双轨质量核验与跨端伴读系统。

- **AI 编译与核验引擎（`probe_engine/`）**：Python 3.12 + FastAPI + LangGraph + ChromaDB
  - 四级结构解析（书—章—节—段 `para_id`）、轻量全局概念表（GCEMB `<= 80`）
  - 双源隔离生成（`BOOK_CONTENT` 与 `EXTERNAL_EXTENSION`）
  - 第一轨对内质检（忠实度/完整性评估、坐标级定点重写 Diff、`<= 100` 字短引文降级）
  - 第二轨对外批判核验（扁平 `ArgumentSkeleton`、Wikipedia / OpenAlex / Crossref 顺序检索、HTTPS URL 代码层固化）
  - 四级 SHA-256 增量级联缓存（`Key_parse -> Key_gen -> Key_eval -> Key_agg`）
- **业务后端（`backend/`）**：Java 17 + Spring Boot 3 + MyBatis-Plus + Flyway（`V1–V4`）+ Caffeine + MySQL 8.0
  - 零 AI 推理职责，负责图书上传（Zip Bomb / Zip-Slip 校验）、版权策略（`PUBLIC_DOMAIN` / `RESTRICTED_SANDBOX`）、异步任务编排、只读资产分发与缓存一致性
- **PC 管理与质检看板（`admin-web/`）**：Vue 3 + TypeScript + Vite + Element Plus + ECharts
  - 书目与版权管理、编译任务监控、指标图表、坐标级 Diff 审校与单章增量刷新
- **跨端伴读客户端（`companion-app/`）**：Uni-app（Vue 3 + TypeScript），支持移动 H5 与 Android APK
  - 书架、双源阅读器、`<= 100` 字短引文弹窗、概念跳转、批判核验卡、离线快照与端侧原生 TTS 朗读

---

## 目录结构

```text
.
├── probe_engine/     # Python AI 预编译、核验引擎与评测套件
├── backend/          # Spring Boot 3 业务后端与 Flyway 迁移脚本
├── admin-web/        # Vue 3 PC 管理与质检看板
├── companion-app/    # Uni-app 跨端伴读客户端（H5 + Android APK）
├── docker/           # MySQL 8.0 容器初始化脚本
├── scripts/          # 本地基础设施与四端启停脚本
├── docker-compose.yml
└── .env.example
```

---

## 环境要求

- Docker Desktop（用于运行本地 MySQL 8.0 容器）
- Python 3.12（建议使用纯 ASCII 路径虚拟环境）
- JDK 17（后端通过 `backend\mvnw.cmd` 构建）
- Node.js 22+ 与 `npm`
- （可选）HBuilderX 与 Android SDK `adb`（仅 Android APK 打包与真机调试需要）

---

## 快速开始（Windows PowerShell 5.1）

> 仓库不包含任何真实密钥、数据库文件或电子书语料，请先复制模板填入本地配置。

### 1. 复制配置模板

```powershell
Copy-Item '.env.example' '.env'
Copy-Item 'probe_engine\.env.example' 'probe_engine\.env'
Copy-Item 'backend\src\main\resources\application-local.yml.example' 'backend\src\main\resources\application-local.yml'
```

按需填写 `.env`、`probe_engine\.env` 与 `backend\src\main\resources\application-local.yml` 中的数据库口令、内部调用令牌 `INTERNAL_API_TOKEN` 及模型网关配置。

如需指定本机 `python`、`java` 或 `adb` 绝对路径，可复制 `scripts\dev.local.ps1.example` 为 `scripts\dev.local.ps1`（已被本地忽略），或直接设置环境变量 `BISHE_PYTHON_EXE`、`BISHE_JAVA_EXE`、`BISHE_ADB_EXE`。

### 2. 启动 MySQL 8.0 容器

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\dev-infra.ps1 start
```

### 3. 测试与构建

```powershell
# Python AI 引擎测试
pytest -v probe_engine\tests

# Java 后端测试与打包（确保 JAVA_HOME 指向 JDK 17）
Set-Location backend
.\mvnw.cmd -B -ntp verify
Set-Location ..

# PC 管理看板
Set-Location admin-web
npm ci; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
npm run type-check; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
npm run test; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
npm run build
Set-Location ..

# 跨端伴读客户端
Set-Location companion-app
npm ci; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
npm run type-check; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
npm run test; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
npm run build:h5
Set-Location ..
```

### 4. 一键启停四端服务

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\dev-stack.ps1 start
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\dev-stack.ps1 status
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\dev-stack.ps1 stop
```

默认仅绑定 `127.0.0.1` 回环地址（后端 `:8080`、AI 服务 `:8000`、管理看板 `:5173`、伴读 H5 `:5174`）；真机局域网联调可加 `-BindLan`（AI 内部服务始终保持仅回环绑定）。

---

## 说明

- `probe_engine/README.md` 提供 AI 引擎各阶段运行与评测细节。
- `companion-app/ANDROID_APK_GUIDE.md` 提供 Android APK 打包、USB `adb reverse` 与离线快照说明。
- 版权受限图书不会随仓库分发，请仅使用个人合法持有的电子书文件，并遵守 `RESTRICTED_SANDBOX` 策略下的短引文长度限制（`<= 100` 字符）。
