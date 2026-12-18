# Codex × Antigravity 协作编排器（Windows 版） / Codex × Antigravity Orchestrator (Windows)

> [中文说明](#中文说明) | [English Guide](#english-guide)

---

<a id="中文说明"></a>
## 中文说明

### 1. 项目介绍

**Codex × Antigravity 协作编排器** 是一款面向 **Windows x64** 的本地桌面协作工具（基于 `pywebview` + Microsoft Edge WebView2）。它通过调用你本机已安装并登录的 **Antigravity (`agy`) CLI** 与 **OpenAI Codex (`codex`) CLI**，自动串联「规划 → 编码 → 审查 → 修订」的闭环开发流程，并提供对话记录管理、单独执行模式、自定义记录存储位置、项目快照回滚、累计文件 Diff 查看及真实账户额度监控。

#### 核心特性
- **多轮自动协作流与单独执行**：
  - 默认「**双端协作**」流程为 **Antigravity 规划 → Codex 执行实现 → Antigravity 审查**；若需修改则由 Codex 修订后再次提交审查（默认最多 10 轮，可在界面中调整上限或人工接管判定）。
  - 支持「**单独执行**」（界面下拉切换「仅 Codex」/「仅 Antigravity」，或通过自然语言指令如 `@Codex`、`只让 Codex 操作`、`仅使用 Antigravity` 自动路由），单独执行时跳过轮回审查与自动验收快照。
- **对话记录与历史追踪**：
  - 侧栏「**对话记录**」按今天、昨天、过去 7 天和更早分组展示，支持「全部项目 / 当前项目」筛选与分页（每页 30 条），本地时间滚动保留 30 天内活动任务及附件。
  - 「**新建对话**」（`Ctrl+N`）开启独立对话，「**追加**」自动附带同一对话最近最多 8 条消息节选（总计最多 8,000 字符）。
- **自定义记录存放位置**：
  - 在「**设置 → 记录存放位置**」中可分别为 **聊天记录**（`tasks.sqlite` + `tasks/`）、**运行日志**（`app.log` + `agy.log`）、**项目快照**（`history/`）与 **额度记录**（`quota.sqlite`）指定独立的本地空文件夹（配置保存在 `locations.json`），保存时自动校验并复制迁移现有记录（原文件保留为备份）。
- **本地安全与过程隔离**：
  - 通过 Windows Job Object 管理子进程树；每次仅在 `127.0.0.1` 随机端口提供 3 个静态界面资源，数据与操作通过窗口桥接通信；支持排除敏感目录（默认排除 `.git`、`node_modules`、`.venv`、`.env` 等）。
- **项目快照与回滚**：支持一键保存与恢复项目快照（全量保留最近 10 份非排除文件快照），并以 SQLite 记录每轮变更和原始输出日志。
- **真实额度与模型档位同步**：每端独立查询并读取 Codex `app-server`（`model/list`、`account/rateLimits/read`）和 Antigravity（`agy models`、`agy usage --json`）额度与模型档位，并在本地 SQLite 中统计 5 小时与每周滚动用量。

> **关于本仓库版本**：本公开仓库为 **Windows 源码版**（位于 `CodexAntigravity-Win/`）。为防止泄露个人环境信息，源码中的所有本机路径配置均已**删除留空**，且不包含第三方 CLI（`codex` / `agy`）、个人凭据或本地运行数据。请按照下方教学步骤配置你自己的本地路径后使用。

---

### 2. 环境准备（Windows x64）

在开始前，请确保你的电脑已准备好以下环境：

1. **操作系统**：Windows 10 / Windows 11（64 位）。
2. **Microsoft Edge WebView2 运行时**：一般 Windows 11 已自带；若启动提示缺少，请安装 [Microsoft Evergreen WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/)。
3. **Python 3.12（x64）**：用于运行源码、测试或打包为独立 `.exe`（建议安装时勾选 `Add Python to PATH`，或保留完整 `python.exe` 路径）。
4. **Codex CLI 与 Antigravity CLI（`agy`）**：
   - 请分别在本机安装并登录好 `codex` 与 `agy`（官方下载与文档可参考 [Antigravity 下载页](https://antigravity.google/download/)）。
   - 编排器不读取或存储你的 API Key，而是直接使用你当前 Windows 用户的 CLI 登录态。

---

### 3. 教学步骤：配置路径与运行构建

#### 第 1 步：获取代码并进入 Windows 版目录

```powershell
git clone git@github.com:LuYiwen007/CodexAntigravity.git
# 或者使用 HTTPS：
# git clone https://github.com/LuYiwen007/CodexAntigravity.git
cd CodexAntigravity\CodexAntigravity-Win
```

#### 第 2 步：配置程序运行与构建根目录（必填，当前已留空）

程序需要一个本地绝对路径作为根目录，用于存放打包产物（`app\`）、构建环境（`build\`）、独立工具（`tools\`）和运行数据（`data\`，包含 `providers.yaml`、`locations.json`、SQLite、快照和日志）。

你可以在以下 **两种方式** 中任选其一（推荐方式 A）：

- **方式 A（推荐，直接修改源码和构建脚本中的留空配置，双击即可运行）：**
  1. 打开 [`src/config.py`](src/config.py)，找到留空的 `BASE_DIR`，填入你想安装的绝对路径（注意使用 `r"..."` 原始字符串），例如：
     ```python
     BASE_DIR = r"D:\CodexAntigravityOrchestrator"
     ```
  2. 打开 [`build_win.ps1`](build_win.ps1)，找到留空的 `$DefaultBaseDir`，填入与上面**一致**的路径，例如：
     ```powershell
     $DefaultBaseDir = 'D:\CodexAntigravityOrchestrator'
     ```

- **方式 B（通过环境变量 `CODEX_AGY_BASE` 指定）：**
  - 在 Windows「系统/用户环境变量」中新增 `CODEX_AGY_BASE`，值为你的安装根目录（例如 `D:\CodexAntigravityOrchestrator`）。
  - 或者在 PowerShell 临时会话中设置：
    ```powershell
    $env:CODEX_AGY_BASE = 'D:\CodexAntigravityOrchestrator'
    ```
  > 注意：如果只是临时设置环境变量打包，之后直接双击 `.exe` 启动时仍需系统环境变量中有 `CODEX_AGY_BASE`，否则请在 `src/config.py` 中直接填写 `BASE_DIR`。

#### 第 3 步：配置 Codex 与 Antigravity CLI 路径（可选，默认留空自动探测）

[`config/providers.default.yaml`](config/providers.default.yaml) 中 `codex.path` 和 `agy.path` 默认留空（`''`）。程序会按以下优先级获取路径：

1. **手工指定路径优先**：
   - 你可以在首次启动进入软件右上角「**设置**」界面，通过文件选择器指定 `codex` / `agy` 的 `.exe`、`.cmd` 或 `.bat` 路径并保存；
   - 或在运行前修改 [`config/providers.default.yaml`](config/providers.default.yaml)（或运行一次后修改 `<你的根目录>\data\providers.yaml`）中的 `path` 字段。
2. **留空自动探测**：程序会自动搜索以下位置：
   - `<你的根目录>\tools\`（例如你也可以将独立下载的 `agy.exe` 放到该目录）
   - 系统 `PATH` 环境变量
   - `%APPDATA%\npm`、`%USERPROFILE%\.local\bin`
   - `%LOCALAPPDATA%` 常见安装目录及 Microsoft Store `OpenAI.Codex_*` 安装包目录

#### 第 4 步：安装依赖、运行测试并打包为 Windows EXE

在配置好第 2 步的路径后，在 `CodexAntigravity-Win` 目录打开 PowerShell 运行：

```powershell
# 默认打包为目录版（推荐，启动最快）：<你的根目录>\app\CodexAntigravity.exe
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\build_win.ps1
```

常用可选参数：
- 若未修改 `build_win.ps1` 中的 `$DefaultBaseDir`，可直接传参：
  ```powershell
  powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\build_win.ps1 -BaseDir "D:\CodexAntigravityOrchestrator"
  ```
- 指定 Python 解释器路径：`-PythonExe "C:\Python312\python.exe"`
- 打包为单文件 EXE：`-OneFile`
- 跳过单元测试：`-SkipTests`

打包脚本会自动在 `<你的根目录>\build\venv` 创建虚拟环境、安装 [`requirements.txt`](requirements.txt)、运行 `pytest` 测试、使用 PyInstaller 打包到 `<你的根目录>\app\CodexAntigravity.exe`，并在桌面创建「Codex × Antigravity 编排器」快捷方式。

> **如果不打包、直接从源码运行**：
> ```powershell
> python -m venv .venv
> .\.venv\Scripts\Activate.ps1
> pip install -r requirements.txt
> pytest -q
> $env:PYTHONPATH = "src"
> $env:CODEX_AGY_BASE = "D:\CodexAntigravityOrchestrator"
> python src\main.py
> ```

#### 第 5 步：首次启动与使用

1. 双击 `<你的根目录>\app\CodexAntigravity.exe` 或桌面快捷方式启动程序。
2. 点击「**设置**」，确认 `Codex` 与 `Antigravity` 路径已识别；若提示 Antigravity 未登录，可点击「登录 Antigravity」按提示完成授权。
3. 如需将聊天记录、运行日志、快照或额度数据库存放到其他磁盘，可在「**设置 → 记录存放位置**」中为每类记录分别选择空文件夹并保存迁移。
4. 点击「**选择项目目录**」，选择你要开发的具体项目文件夹（不要选磁盘根目录、系统目录或安装根目录）。
5. 建议先点击保存一份**快照**，再选择协作模式（双端协作 / 仅 Codex / 仅 Antigravity），输入需求并发送任务。

---

### 4. 目录结构说明

配置并构建完成后，目标安装目录下会包含：

| 目录 / 文件 | 说明 |
| --- | --- |
| `src_project\` | 本目录源码、测试、默认配置与构建脚本 |
| `app\` | PyInstaller 打包后的 `CodexAntigravity.exe` 及 `_internal` 依赖 |
| `data\` | 默认运行数据：`providers.yaml`、`locations.json`、`tasks.sqlite`、`quota.sqlite`、`tasks\`、`logs\`、`history\`、`webview\` |
| `build\` | 本地 Python 虚拟环境、PyInstaller 缓存与历史打包备份 |
| `tools\` | 可选目录，可放置独立的 `agy.exe` 等工具 |

> **隐私提示**：`data\` 目录（及自定义记录位置）中的对话记录、项目快照、任务差异和原始日志均为本地明文存储，请勿将其提交到公开代码仓库（`.gitignore` 已默认忽略 `data/`、`app/`、`build/`、`tools/`）。

---

<a id="english-guide"></a>
## English Guide

### 1. Project Introduction

**Codex × Antigravity Orchestrator** is a Windows x64 local desktop collaboration tool built with `pywebview` and Microsoft Edge WebView2. It orchestrates your locally installed and authenticated **Antigravity (`agy`) CLI** and **OpenAI Codex (`codex`) CLI** into an automated **Plan → Implement → Review → Revise** workflow, featuring conversation history, solo execution modes, customizable storage locations, project snapshots & restore, cumulative diffs, and real CLI quota tracking.

#### Key Features
- **Automated Collaboration Loop & Solo Mode**:
  - Default **Collaboration** mode: Antigravity plans → Codex writes code → Antigravity reviews. If revisions are requested, Codex fixes and re-submits for review (up to `max_rounds`, default 10, with manual pause/resume/override support).
  - Supports **Solo Execution** (**Codex Only** or **Antigravity Only**) via UI selector or natural-language routing hints (e.g. `@Codex`, `only use Antigravity`), bypassing multi-round review and auto-acceptance snapshots.
- **Conversation History & Threads**:
  - Sidebar **Conversation History** grouped by Today, Yesterday, Last 7 Days, and Earlier, filterable by current project or all projects (30 items per page, 30-day rolling retention).
  - **New Chat** (`Ctrl+N`) starts a fresh thread; **Append** includes excerpts of up to the last 8 messages (up to 8,000 chars total) from the current thread.
- **Custom Record Storage Locations**:
  - Under **Settings → Storage Locations**, relocate **Chats** (`tasks.sqlite` + `tasks/`), **Logs** (`app.log` + `agy.log`), **Snapshots** (`history/`), and **Quota** (`quota.sqlite`) to separate local empty folders (persisted in `locations.json`) with safe migration and original-file backup.
- **Local Isolation & Safety**: Child process trees are bound to a Windows Job Object; static UI assets are served only over a random `127.0.0.1` loopback port with URL-verified bridge calls; sensitive paths (`.git`, `node_modules`, `.venv`, `.env`, etc.) are excluded by default.
- **Snapshots & History**: Keeps up to 10 recent project snapshots (with metadata and rollback support) alongside SQLite-backed task diffs and streaming raw logs.
- **Quota & Model Level Sync**: Queries Codex `app-server` (`model/list`, `account/rateLimits/read`) and Antigravity (`agy models`, `agy usage --json`) independently and maintains local 5-hour / weekly rolling stats in SQLite.

> **Note on this public release**: This Windows edition lives in `CodexAntigravity-Win/`. All machine-specific absolute paths have been **cleared and left blank** for privacy and portability. No third-party CLIs, credentials, or runtime data are bundled. Follow the setup steps below to configure paths for your own Windows machine.

---

### 2. Prerequisites (Windows x64)

1. **OS**: Windows 10 / Windows 11 (64-bit).
2. **Microsoft Edge WebView2 Runtime**: Pre-installed on most Windows 11 systems; otherwise install the [Microsoft Evergreen WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/).
3. **Python 3.12 (x64)**: Needed to run tests, run from source, or build the standalone `.exe`.
4. **Codex CLI & Antigravity CLI (`agy`)**: Install and sign in to both CLIs under your Windows user account (see [Antigravity Download](https://antigravity.google/download/)). The orchestrator relies on your existing local CLI sessions and never stores API keys.

---

### 3. Step-by-Step Setup Tutorial

#### Step 1: Clone the Repository & Enter the Windows Folder

```powershell
git clone git@github.com:LuYiwen007/CodexAntigravity.git
# Or via HTTPS:
# git clone https://github.com/LuYiwen007/CodexAntigravity.git
cd CodexAntigravity\CodexAntigravity-Win
```

#### Step 2: Configure the Installation & Runtime Root Path (Required — Currently Blank)

The application needs an absolute base folder on your PC to store the built app (`app\`), build artifacts (`build\`), optional standalone tools (`tools\`), and runtime data (`data\`).

Choose **either** Option A (recommended) or Option B:

- **Option A (Recommended — Edit the blank variables in code & build script):**
  1. Open [`src/config.py`](src/config.py) and fill in `BASE_DIR` with your desired local absolute path, for example:
     ```python
     BASE_DIR = r"D:\CodexAntigravityOrchestrator"
     ```
  2. Open [`build_win.ps1`](build_win.ps1) and fill in `$DefaultBaseDir` with the **same** path:
     ```powershell
     $DefaultBaseDir = 'D:\CodexAntigravityOrchestrator'
     ```

- **Option B (Via `CODEX_AGY_BASE` environment variable):**
  - Set a persistent User/System environment variable `CODEX_AGY_BASE` to your installation folder (e.g. `D:\CodexAntigravityOrchestrator`), or set it in PowerShell:
    ```powershell
    $env:CODEX_AGY_BASE = 'D:\CodexAntigravityOrchestrator'
    ```
  > Note: If you double-click the compiled `.exe` directly without a persistent `CODEX_AGY_BASE` environment variable, make sure `BASE_DIR` in `src/config.py` is filled in before building.

#### Step 3: Configure Codex & Antigravity CLI Paths (Optional — Blank = Auto-Detect)

In [`config/providers.default.yaml`](config/providers.default.yaml), `codex.path` and `agy.path` are left blank (`''`) so the app auto-discovers your installed CLIs across:
- `<BASE>\tools\` (you may drop a standalone `agy.exe` here)
- System `PATH`
- `%APPDATA%\npm`, `%USERPROFILE%\.local\bin`, `%LOCALAPPDATA%`
- Microsoft Store `OpenAI.Codex_*` package paths resolved from Windows Registry

To override manually, select `.exe`, `.cmd`, or `.bat` executables in the app's **Settings** dialog, or set `path` in `config/providers.default.yaml` / `<BASE>\data\providers.yaml`.

#### Step 4: Install Dependencies, Run Tests & Build Windows EXE

From `CodexAntigravity-Win` in PowerShell:

```powershell
# Builds <BASE>\app\CodexAntigravity.exe (--onedir by default)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\build_win.ps1
```

Useful build flags:
- `-BaseDir "D:\CodexAntigravityOrchestrator"` — pass the root path via CLI instead of editing `$DefaultBaseDir`
- `-PythonExe "C:\Python312\python.exe"` — specify a Python interpreter explicitly
- `-OneFile` — package as a single-file executable
- `-SkipTests` — skip `pytest` during build

Or run directly from source without building an `.exe`:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
pytest -q
$env:PYTHONPATH = "src"
$env:CODEX_AGY_BASE = "D:\CodexAntigravityOrchestrator"
python src\main.py
```

#### Step 5: First Launch

1. Run `<BASE>\app\CodexAntigravity.exe` (or the desktop shortcut created by `build_win.ps1`).
2. Open **Settings** to confirm both `codex` and `agy` paths are detected and signed in, and optionally customize **Storage Locations**.
3. Click **Select Project Folder** to pick a target workspace (avoid disk roots, OS folders, or the orchestrator install folder).
4. Optionally take a manual **Snapshot** before starting your first task.

---

### 4. Runtime Directory Layout & Privacy Notice

Once built and launched, `<BASE>` will contain:
- `src_project\` — Source copy used by the build script
- `app\` — Compiled `CodexAntigravity.exe` and `_internal\` dependencies
- `data\` — `providers.yaml`, `locations.json`, `tasks.sqlite`, `quota.sqlite`, `tasks\`, `logs\`, `history\`, `webview\`
- `build\` — Local build virtual environment, caches, and backups
- `tools\` — Optional folder for standalone CLI binaries such as `agy.exe`

> **Privacy Notice**: Everything inside `data\` (and any custom storage directories) is stored locally in plaintext. Never commit `data/`, `app/`, `build/`, or `tools/` to a public repository (all are ignored by `.gitignore`).
