# Companion App Android APK 打包与真机联调指南

> 适用工程：`<project-root>\companion-app`（Uni-app Vue 3，目标产物：Android 调试/演示 APK + 移动 H5）  
> 核心约束：本项目使用端侧原生 `android.speech.tts.TextToSpeech` 听书（无服务端 TTS），并已内置离线快照与受限版权沙箱缓存脱敏机制。

---

## 一、工具链检查

在 **Windows PowerShell 5.1** 中核对以下依赖与产物（禁止使用 `&&` 或 `||` 拼接命令）：

| 工具 / 产物 | 实测路径或版本 | 用途 |
| --- | --- | --- |
| Node.js | `v22.20.0` | 执行 `npm` 依赖管理与 Uni-app 编译 |
| App 构建产物 | `companion-app\dist\build\app\manifest.json` | 供 HBuilderX 导入打 Android APK |
| HBuilderX | `<HBuilderX-dir>` | Android 云打包 / 自定义调试基座 |
| ADB | `<android-sdk>\platform-tools\adb.exe` | USB 调试连接、端口反向代理与日志查看 |

核对命令与 App 端编译：

```powershell
node -v
Test-Path '<HBuilderX-dir>'
Test-Path '<android-sdk>\platform-tools\adb.exe'

Set-Location '<project-root>\companion-app'
npm run build:app
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
Test-Path 'dist\build\app\manifest.json'
```

---

## 二、HBuilderX 导入与 Android APK 打包步骤

### 1. 已预置的 Android 清单配置（`companion-app/src/manifest.json`）

`src/manifest.json` 的 `app-plus.distribute.android` 节点已配置以下关键项，无需手动改源码：

- `"usesCleartextTraffic": true`：允许联调与局域网演示阶段访问 `http://127.0.0.1:8080` 或 `http://<PC-LAN-IP>:8080`。
- `<uses-permission android:name="android.permission.INTERNET"/>`：网络请求权限。
- `<uses-permission android:name="android.permission.ACCESS_NETWORK_STATE"/>`：网络状态探测权限（供离线模式/弱网提示配合）。

### 2. 导入并打包

1. 打开 `<HBuilderX-dir>` -> **文件 → 导入 → 从本地目录导入**，选择 `<project-root>\companion-app`。
2. 确认 HBuilderX 已识别为 `uni-app (Vue 3)` 工程（必要时先执行一次 `npm run build:app` 生成 `dist\build\app\manifest.json` 并刷新工程）。
3. **方式 A：云打包（推荐生成答辩演示 APK）**
   - 菜单栏 **发行 → 原生 App-云打包** -> 勾选 **Android（apk包）**。
   - 包名与签名：演示调试可选「使用公共测试证书」，如 DCloud 要求 `appid`，在 `manifest.json` 的可视化界面点击「重新获取」（注意：若要提交代码请避免泄露私有证书或密钥文件）。
   - 等待云端编译完成后下载 `.apk`，严禁将 `*.apk` 提交到 Git（根目录 `.gitignore` 应保持忽略）。
4. **方式 B：自定义调试基座 / 真机运行**
   - 连接 Android 手机并开启「开发者选项 → USB 调试」。
   - 菜单栏 **运行 → 运行到手机或模拟器 → 运行到 Android App 基座**。
5. **通过 ADB 安装 APK（可选）**：
   ```powershell
   & '<android-sdk>\platform-tools\adb.exe' install -r '<path-to-your-app.apk>'
   ```

---

## 三、三种联调与答辩演示模式

### 模式 1：USB 数据线 `adb reverse`（最稳定，零局域网波动）

1. 启动本机后端与 AI 服务（可选 `-SkipFrontend` 节省资源）：
   ```powershell
   .\scripts\dev-stack.ps1 start -SkipFrontend
   ```
2. 执行端口反向代理脚本：
   ```powershell
   .\scripts\dev-stack.ps1 adb-reverse
   ```
   脚本会自动校验 `adb devices` 中存在已授权的 `device`，执行 `adb reverse tcp:8080 tcp:8080` 并输出 `adb reverse --list`。
3. 打开 Companion App **设置页 → 后端服务地址**，填入：
   ```text
   http://127.0.0.1:8080
   ```
   点击「保存地址」并执行连通性检测。

> 注：FastAPI（`:8000`）始终仅绑定 `127.0.0.1`，手机端**仅**通过 Spring Boot（`:8080`）访问只读资产接口。若 PowerShell 5.1 提示脚本未数字签名，请在命令前加 `powershell -NoProfile -ExecutionPolicy Bypass -File`。

### 模式 2：局域网 / 手机热点无线联调（`-BindLan`）

1. 将 PC 与测试手机接入同一 Wi-Fi 或手机热点，以局域网模式启动：
   ```powershell
   .\scripts\dev-stack.ps1 start -BindLan
   ```
   后端 `SERVER_ADDRESS=0.0.0.0` 会放开监听（`FastAPI :8000` 仍保持 `127.0.0.1` 回环）。
2. Spring Boot 后端（`backend/src/main/resources/application.yml`）的 CORS 白名单已放行以下内网地址段：
   - `http://localhost:*`、`http://127.0.0.1:*`
   - `http://192.168.*:*`、`http://172.*:*`、`http://10.*:*`
3. 查看 PC 当前无线/热点 IPv4 地址（`ipconfig`），在 App **设置页 → 后端服务地址** 填入 `http://<PC-LAN-IP>:8080` 并保存。若连接超时，请检查 Windows 防火墙是否放行 TCP `8080` 入站（仅限专用网络）。

### 模式 3：离线演示模式（答辩断网保底）

1. **提前联网预缓存**：在 USB 或局域网连通状态下进入目标图书目录页，点击 **「下载离线快照」**（缓存书架、目录、章节解读、概念表与引用预览）。
2. **开启离线模式**：在 App **设置页** 打开 **「离线演示模式」** 开关，开启后仅读取本地 `uni` 存储快照，不主动发起后端 API 请求。
3. **版权沙箱本地缓存合规保障**：`companion-app/src/utils/offlineCache.ts` 在写入引用预览快照时自动调用 `sanitizePreviewForCache()`，确保 `RESTRICTED_SANDBOX` 书籍本地缓存中 **`fullText: null`** 且短引文严格 **`<= 100` 字符**，避免受限原文落盘泄漏。

---

## 四、Android 真机 `TextToSpeech` 中文语音包核验

### 1. 手机系统侧检查

1. 打开 Android **设置 → 系统 / 无障碍 → 文字转语音（TTS）输出**。
2. 确认首选引擎已安装中文（中国大陆 `zh-CN` / `Locale.CHINA`）离线语音包（部分厂商 ROM 默认无谷歌/系统中文语音数据，需提前在系统商店或引擎设置中下载）。
3. 点击系统页「试听」确认可正常出声，再返回 Companion App 进入章节阅读页点击底部听书播放条。

### 2. App 端实现与容错特性（`companion-app/src/utils/tts.ts`）

`AndroidNativeTtsEngine` 已内置以下真机稳定性保障：

- **单实例初始化去重**：通过 `initializing` 状态与 `pendingCallback` 队列防止快速连点触发重复 `newObject('android.speech.tts.TextToSpeech', ...)`。
- **失败初始化重试清理**：当 `onInit(status)` 返回非 `0` 时自动调用 `shutdown()`、置空 `this.tts` 与 `this.ready`，确保下一次点击播放可重新发起初始化而不卡死。
- **1500ms 冷启动宽限窗口**：首次调用 `speak()` 后若 `isSpeaking()` 尚未立即变为 `true`，`pollUntilIdle` 会保留 `waitedMs < 1500` 的冷启动轮询宽限，避免 Android TTS 引擎预热期间误判播报结束并跳过整段内容。
- **长文本切分与拓展来源播报**：按句切分单切片上限 `1200` 字符；开启书外拓展朗读时自动在拓展块前播报「以下为书外拓展。」提示语。
