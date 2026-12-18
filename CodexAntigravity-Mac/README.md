# Codex × Antigravity 协作编排器（macOS 版） / Codex × Antigravity Orchestrator (macOS)

> [中文说明](#中文说明) | [English Guide](#english-guide) | [Windows](../CodexAntigravity-Win/README.md)

---

<a id="中文说明"></a>
## 中文说明

### 1. 项目介绍

**macOS 版 1.2.1** 通过本机的 Codex 和 Antigravity 命令行工具协作开发。窗口使用 Python、`pywebview` 和系统 WKWebView。界面随应用一起打包，无需 Node、Chromium 或本地 HTTP 服务。仓库提供源码和构建脚本，两个 CLI 需另行安装。

| 执行方式 | 行为 |
| --- | --- |
| 自动协作 | Antigravity 规划，Codex 编码，Antigravity 审查。需要修订时，Codex 修改并自检后再送审。默认最多 10 轮，审查通过后自动保存快照。 |
| 仅 Codex / 仅 Antigravity | 只向指定的一方提交任务，跳过轮回审查。可手动保存快照。以 `/codex` 或 `/agy` 开头的指令优先于下拉框，冲突时暂停发送。 |

- **历史对话**按项目路径分开，保留最近一个自然月内活跃的对话。切回项目后可以接着聊。
- **文件变更**按轮次展示累计差异和审查批注。程序按文件清单与 SHA-256 比对，点开文件再计算文本差异。项目无需 Git 仓库。二进制及大文件仅显示变更信息。
- **暂停**在当前步骤结束后生效。终止会停止子进程，保留已写入的文件。如果审查中断，选回原项目和历史对话，清空输入框后点「从审查继续」。程序会先确认项目文件仍与上次记录一致。

### 2. 环境准备

- 使用 macOS 和 Python 3.10 或更高版本。已在 Apple Silicon（arm64）和 Python 3.13 上验证构建。Intel Mac 未验证。
- 构建机需要系统的 `codesign`、`plutil`、`ditto` 和首次安装 [Python 依赖](requirements.txt) 所需的网络。运行任务还依赖 `/usr/bin/sandbox-exec`。
- 在本机分别准备可执行文件 `codex` 和 `agy`。已适配的版本包括 Codex CLI `0.178.0-alpha.5` 和 Antigravity CLI `1.5.32`。不同版本的命令行选项可能不同，遇到兼容性提示时先检查对应 CLI 的帮助。

### 3. 获取源码、构建与使用

#### 第 1 步　获取代码

建议在普通本地目录构建。以下命令使用 SSH，也可从 GitHub 下载源码 ZIP，解压后进入 `CodexAntigravity-Mac`。

```sh
git clone git@github.com:LuYiwen007/CodexAntigravity.git
cd CodexAntigravity/CodexAntigravity-Mac
```

#### 第 2 步　生成应用

```sh
./build_mac.sh
```

[构建脚本](build_mac.sh) 创建 `build/venv`、安装依赖、使用 PyInstaller 打包并进行本地签名校验。首次创建环境优先使用 `python3.13`，其次使用 `python3`。可用 `PYTHON` 指定解释器，用 `APP_ICON` 指定替换 [默认图标](assets/AppIcon.icns) 的 `.icns` 文件。构建目录和运行数据目录均有默认值，无需编辑源码。

| 构建产物 | 使用方法 |
| --- | --- |
| `dist/CodexAntigravity.app` | 在 Finder 中双击，或移到「应用程序」后双击。应用自带 Python 运行环境，启动不会打开终端。 |
| `dist/CodexAntigravity.zip` | 传输到兼容的 Mac 时使用，以保留权限和符号链接。目标 Mac 仍需准备 CLI。 |

构建使用本地 ad hoc 签名，未经 Apple 公证。若系统拦截首次打开，先核实构建来源和完整性，再按 [Apple 说明](https://support.apple.com/zh-cn/102445) 在「系统设置 → 隐私与安全性」中确认。若提示应用损坏或恶意软件，请停止打开并重新检查源码和构建过程。

**严格校验提示 `com.apple.FinderInfo` 时**，同步目录可能给导出的应用附加了 Finder 元数据。将构建生成的 ZIP 解压到未同步的本地目录，进入解压目录重新校验。校验失败时请在干净的本地目录重新构建。

```sh
/usr/bin/codesign --verify --deep --strict --verbose CodexAntigravity.app
```

#### 第 3 步　配置 CLI 与账号

1. 打开左下角「设置」。[默认配置](config/providers.default.yaml) 中的 `codex.path` 和 `agy.path` 均留空。应用自动搜索自己的 `bin/`、Homebrew、`/usr/local/bin`、`~/.local/bin`、常用 Codex 应用目录及继承的 PATH。找不到时，填写指向可执行文件本身的绝对路径，保存后重新打开设置。
2. 任务使用各自独立的登录目录。首次使用时，将设置中所选 CLI 下方的登录命令复制到终端执行一次，按提示完成授权。不要将密码或令牌填入设置。
3. 顶部模型与 Effort 可以保留「CLI 默认」。要补充模型，在设置里每行填写一个可用模型 ID。Codex 按模型提供推理档位，Antigravity 按 CLI 支持的档位选择。

#### 第 4 步　启动第一个任务

1. 选择一个具体的项目文件夹，建议先点「保存快照」。请勿选择用户主目录、系统根目录或应用数据目录。
2. 选择执行方式，输入需求，按 ⌘ + Return 发送。切到「文件变更」查看差异。审查结果无法解析时，可核对原文后人工通过或要求修改。
3. 选择项目后，窗口每 5 秒检查双方状态和额度。Codex 使用 `account/rateLimits/read`，Antigravity 使用 `agy usage --json`。某个窗口显示「官方未提供」时，可在设置中填写本地上限或已知剩余百分比。额度用尽时，聊天区会标出对应服务。
4. 「额度来源」默认查询本机 CLI 登录账号。要核对实际任务账号，请选择「编排器独立任务账号」。切换额度来源不会改变任务登录。任务因限额暂停后，待额度恢复再点「继续」。

#### 可选　运行测试或直接从源码启动

构建脚本与测试分开执行。以下命令复用构建环境，测试使用临时项目和模拟适配器，无需模型账号。

```sh
build/venv/bin/python -m pip install pytest
build/venv/bin/python -m pytest -q
```

仅需运行源码时，可以跳过打包，在本目录执行以下命令。

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python src/main.py
```

### 4. 数据位置与使用边界

默认数据目录为 `~/Library/Application Support/CodexAntigravityOrchestrator/`。在 Finder 中按 ⇧⌘G 可前往。

| 路径 | 用途 |
| --- | --- |
| `providers.yaml` | 首次启动由默认模板生成的本地设置 |
| `events.sqlite`、`runs/` | 对话、审查、每轮清单和文本差异数据 |
| `cli/`、`application.log` | 原始 CLI 输出与应用日志 |
| `history/` | 所有项目合计保留最近 10 份快照，手动保存也计入 |
| `quota.sqlite`、`quota-cache.json` | 本地 5 小时和 7 天滚动用量、服务端额度缓存 |
| `bin/`、`runtime/` | 可选的本地 CLI 和隔离的任务环境，可能包含登录数据 |

- 在「设置 → 记录存放位置」可分别更改聊天、日志和快照目录。任务结束后，选择项目以外、互不嵌套的可写空文件夹。原位置可用时会复制记录并保留原件。切回已有目录时，两处记录不会合并。
- **恢复快照会覆盖受管文件，并删除当前项目多出的受管文件。** 请先核对项目和快照，备份需要保留的改动。排除项和符号链接不参与恢复。
- 任务进程依靠 [macOS 外层沙箱](src/adapters/base.py) 限制访问。协作时 Antigravity 只读项目，Codex 可写。单独执行时，选中的一方可写。外层策略不可用时任务会报错。请勿脱离该策略单独执行适配器中的 Codex 参数。
- 只在可信项目中使用。提示、差异及相关文件内容可能发送给模型服务。排除列表仅控制编排器自身的文件处理，无法保证第三方 CLI 不读取敏感文件。请移走机密资料，勿公开提交本地配置、登录数据、快照或明文记录。

---

<a id="english-guide"></a>
## English Guide

### 1. Project introduction

**Version 1.2.1 for macOS** runs the Codex and Antigravity command-line tools on your Mac. Python and `pywebview` display the bundled interface in WKWebView. There is no Node build step, bundled Chromium or local HTTP server. This directory contains source code and build scripts. Install the CLIs separately. The interface is in Chinese.

| Mode | What happens |
| --- | --- |
| Automatic (自动协作) | Antigravity plans, Codex implements and Antigravity reviews. Codex revises and checks its changes before each new review. The default limit is 10 rounds. Approval saves a snapshot. |
| Codex only (仅 Codex) or Antigravity only (仅 Antigravity) | A single agent receives the task. Review cycles and automatic snapshots are skipped. Start a prompt with `/codex` or `/agy` to override the selector. Conflicting instructions block submission. |

- **Chat history** is grouped by project path. Reopen a project to continue conversations active within the last calendar month.
- **File changes** show cumulative edits and review comments by round. The app compares filesystem manifests and SHA-256 hashes. It computes text diffs on demand and skips previews for binary and large files. Your project does not need a Git repository.
- **Pause** takes effect at the next checkpoint. Stopping ends the running processes and keeps edits already made. To retry an interrupted review, reopen the original project and conversation, clear the prompt and click 从审查继续. The app checks the project against its saved file list first.

### 2. Prerequisites

- macOS with Python 3.10 or newer. The build was verified on Apple Silicon (arm64) with Python 3.13. Intel Macs have not been tested.
- The build uses the system tools `codesign`, `plutil` and `ditto`. Allow network access for the initial [dependency installation](requirements.txt). Agent tasks also require `/usr/bin/sandbox-exec`.
- Install trusted executables named `codex` and `agy`. The adapters were tested with Codex CLI `0.178.0-alpha.5` and Antigravity CLI `1.5.32`. The app checks CLI help for the options it needs. If that check fails, verify your CLI version and supported options.

### 3. Setup and build

#### Step 1. Get the source

Use a local folder outside cloud sync. Clone over SSH or download the source ZIP from GitHub and open the extracted `CodexAntigravity-Mac` folder.

```sh
git clone git@github.com:LuYiwen007/CodexAntigravity.git
cd CodexAntigravity/CodexAntigravity-Mac
```

#### Step 2. Build the app

```sh
./build_mac.sh
```

The [build script](build_mac.sh) creates `build/venv`, installs dependencies, packages the app with PyInstaller and checks its local signature. It prefers `python3.13` and falls back to `python3`. Set `PYTHON` to select an interpreter when creating the environment or `APP_ICON` to replace the [default icon](assets/AppIcon.icns) with another `.icns` file. No path edits in the source are required.

| Output | How to use it |
| --- | --- |
| `dist/CodexAntigravity.app` | Double-click it in Finder or move it to Applications. Python is bundled and no terminal window opens at launch. |
| `dist/CodexAntigravity.zip` | Use this archive to preserve permissions and symbolic links when transferring the app to a compatible Mac. Install both CLIs on the target Mac. |

Local builds have an ad hoc signature and are not notarized by Apple. If macOS blocks the first launch, verify the build and its origin before following [Apple’s guidance](https://support.apple.com/en-us/102445) in System Settings → Privacy & Security. If macOS reports malware or damage, stop and check the source and build.

**If strict verification reports `com.apple.FinderInfo`**, a sync provider may have added metadata to the exported app. Extract the ZIP into a local folder outside cloud sync and run the following command there. Rebuild in a clean local directory if verification still fails.

```sh
/usr/bin/codesign --verify --deep --strict --verbose CodexAntigravity.app
```

#### Step 3. Configure paths and sign in

1. Open Settings (设置) in the lower left. The [default configuration](config/providers.default.yaml) leaves `codex.path` and `agy.path` blank for automatic detection. The app checks its own `bin/`, Homebrew, `/usr/local/bin`, `~/.local/bin`, common Codex app locations and the inherited PATH. If detection fails, enter the absolute path to the executable, save and reopen Settings.
2. Each CLI runs tasks under a separate home directory. For each agent you plan to use, copy its login command from Settings into Terminal once and follow the authorization prompts. Keep passwords and tokens out of Settings.
3. Start with the CLI defaults for both model and effort. Add model IDs one per line in Settings. Codex effort options depend on the model. Antigravity options depend on the installed CLI.

#### Step 4. Run a task

1. Select a specific project folder and save a snapshot (保存快照) before editing. Avoid the filesystem root, your home folder and the app data directory.
2. Choose a mode, enter a prompt and press Command + Return. Open File changes (文件变更) to inspect the diff. If the review cannot be parsed, inspect the response before approving or requesting revisions.
3. After project selection the window checks status and quota every five seconds. Codex uses `account/rateLimits/read` and Antigravity uses `agy usage --json`. If a window is unavailable (官方未提供), set local limits or a known remaining percentage in Settings. Chat identifies the provider when quota runs out.
4. Quota queries use your usual local CLI account by default. To check the account running tasks, select 编排器独立任务账号 under 额度来源. This setting only changes quota queries. If a task pauses for quota, click Continue (继续) after the quota resets.

#### Optional tests and source launch

Tests run separately from the build. They use temporary projects and mock adapters and require no model accounts. To reuse the build environment, run

```sh
build/venv/bin/python -m pip install pytest
build/venv/bin/python -m pytest -q
```

To launch from source without packaging, run these commands inside this directory.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python src/main.py
```

### 4. Local storage and access

Use Shift + Command + G in Finder to open `~/Library/Application Support/CodexAntigravityOrchestrator/`.

| Path | Contents |
| --- | --- |
| `providers.yaml` | Local settings created from the template on first launch |
| `events.sqlite`, `runs/` | Conversations, reviews, manifests and text used for diffs |
| `cli/`, `application.log` | Raw CLI output and application logs |
| `history/` | The latest 10 snapshots across all projects, including manual saves |
| `quota.sqlite`, `quota-cache.json` | Rolling five-hour and seven-day usage, plus cached provider quotas |
| `bin/`, `runtime/` | Optional CLI binaries and isolated task environments that may contain sign-in data |

- Under 设置 → 记录存放位置, choose separate writable, empty folders for chats, logs and snapshots after the task finishes. Keep them outside the project and separate from one another. The app copies available records and leaves the originals in place. Switching back to an existing folder does not merge records.
- **Restoring a snapshot overwrites managed files and removes extra managed files.** Check the project and snapshot and back up any work you need before confirming. Excluded files and symbolic links are skipped.
- Agent processes depend on the [outer macOS sandbox](src/adapters/base.py). In automatic mode Antigravity has read-only project access and Codex can edit. In single-agent mode the selected agent can edit. Tasks fail if the policy cannot be applied. Never reuse the adapter’s internal Codex arguments outside this sandbox.
- Use trusted projects only. Model services may receive prompts, diffs and related file contents. Snapshot and diff exclusions do not prevent third-party CLIs from reading sensitive files. Remove secrets first and keep local configuration, sign-in data, snapshots and plaintext records private.
