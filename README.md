# Workbench

[English](#english) · **[中文说明](#中文)**

## English

**Step away. The work keeps going.** Workbench is a free, open-source tool for managing the AI coding agents on your own Windows PC from your phone's browser. It groups sessions and tasks by project folder, so you can follow agents from several vendors in one place.

[Watch the film](https://github.com/lratusa/Workbench/releases/download/v0.1.0/workbench-film-en.mp4) · [Full guide in English](docs/en.md) · [Phone setup](docs/en.md#connect-a-phone) · [Security](SECURITY.md)

[![Film cover: a notification on the phone, over the proposal the agent found on the PC](docs/media/film-en.jpg)](https://github.com/lratusa/Workbench/releases/download/v0.1.0/workbench-film-en.mp4)

> Recorded on a real iPhone and in PowerShell. The tasks were carried out by Claude Code and by a local model running through Codex CLI. Taps were scripted, waits were trimmed, and some parts are sped up or paused. The narration is text-to-speech, and the sample projects and names are fictional.

### What you can do

| You want to | In Workbench |
| --- | --- |
| Get a file from your PC while you are out | Say what you need it for. An agent looks through the project folder and sends the file to your phone. There is no file browser |
| Check on a project, or start something new | See sessions and tasks grouped by project folder. Send a task, answer an agent's question, or add a requirement while it runs |
| Know what an agent really did | The **Learn** timeline lists what Claude Code and Codex said, which commands they ran and which files they changed. For tasks sent from Workbench, each round's changes are measured from the files, not taken from the agent's report |
| Understand the code | Tap **Explain step** on any entry, or ask for a diagram and tap a node to go deeper. A learning map and questions based on your code help you get to know a project |
| Use a local model | Point Codex CLI at your local server, then send it tasks as usual |
| See how agents review each other | You and your agents set the rules. Workbench neither requires nor controls reviews. It shows the review records it recognizes |

Works with **Codex, Claude Code, Kimi Code and Antigravity CLI (agy)**. What you can do in a session depends on the tool, its version and how the session was started. Terminals that are already open may be read-only. The timeline is step by step for Claude Code and Codex, and shows only file changes for other tools.

### Quick start

You need **Windows 11 x64**, Git and [uv](https://docs.astral.sh/uv/getting-started/installation/), plus at least one supported agent, installed and signed in. The [sample task](docs/en.md#local-quick-start) uses Codex CLI. Explanations, diagrams, learning maps and questions in **Learn** use Claude Code. So does choosing the project and tool automatically when you send a task. Cloud models use your own account's quota.

Run these commands in PowerShell. The default project root is the repository's `examples` folder, and the sample task edits files there, so use a fresh clone.

```powershell
git clone https://github.com/lratusa/Workbench.git
Set-Location Workbench
uv sync --locked --python 3.12
uv run --locked python -m workbench setup --desktop
uv run --locked python -m workbench run
```

Open [127.0.0.1:18473](http://127.0.0.1:18473) and sign in with the passcode stored in the private file whose path `setup` printed. Keep Workbench running while you use it. The interface opens in English.

`--desktop` is optional. It lets Workbench read the agents' session logs on this PC. It shows only sessions inside the chosen project root, and any signed-in phone can see them. Without it, tasks still work, but the timeline does not show what agents said or ran.

To use your phone, keep the PC on and follow [Connect a phone](docs/en.md#connect-a-phone), which uses your own Tailscale network. Never expose the port to the public internet.

**Before you add your own projects.** Workbench is designed for one user. Anyone signed in can change files and run commands as your Windows user, and choosing a project does not limit that access. The providers of the agents you use may receive project content, so only use data you can share with them. This includes **Learn** and choosing the project and tool automatically, which use Claude Code even if your tasks run on a local model. See [Your projects and data](docs/en.md#your-projects-and-data).

The [full guide](docs/en.md) covers the sample task, reviews, languages, your own projects and your data. If Workbench is useful to you, a star helps other people find it.

By Raymond R. Li (李锐). [MIT License](LICENSE) · [Third-party notices](THIRD_PARTY_NOTICES.md)

---

## 中文

**离开电脑，工作不中断。** Workbench 以项目文件夹为中心，统一管理多家 AI agent。在手机上可以派发任务、追加要求、回答提问，接收电脑中的文件，查看 agent 的说明、执行的命令和代码改动，并对不理解的步骤随时提问。

[观看演示视频](https://github.com/lratusa/Workbench/releases/download/v0.1.0/workbench-film-zh.mp4) · [示例教程](docs/demo.md) · [手机连接与桌面会话](docs/setup.md)

[![演示视频封面，手机收到任务通知，并打开 agent 发来的方案文件](docs/media/film-zh.jpg)](https://github.com/lratusa/Workbench/releases/download/v0.1.0/workbench-film-zh.mp4)

> 视频使用 iPhone 和 PowerShell 真实录制，任务由 Claude Code 和经 Codex CLI 接入的本地模型实际执行。点击操作由脚本完成，部分等待过程经过剪辑、加速或定格。解说为合成语音，示例项目和名单均为虚构。

### 主要特点

![左侧为示意图，多家 App 各自管理同一项目。右侧为 Workbench 按项目文件夹集中呈现的手机界面](docs/media/folders.jpg)

| 需求 | Workbench 的做法 |
| --- | --- |
| 在同一项目中使用多家 agent | 「PC 项目」按文件夹列出会话和任务，无需在多个 App 之间切换 |
| 获取电脑中的文件 | 说明用途，由 agent 在项目文件夹中查找并发送到手机。Workbench 本身不提供文件浏览功能 |
| 使用自有设备上的本地模型 | 在 Codex CLI 中接入本地服务后，即可照常派发任务 |
| 了解 agent 的实际操作 | 「学习」的时间线逐条列出 Claude Code 和 Codex 的说明、执行的命令和修改的文件，每一步都可以点击「讲讲这一步」查看讲解。通过 Workbench 派发的任务，每一轮的代码改动由程序直接比对文件得出，不依赖 agent 的自述 |
| 理解并掌握代码 | 可就项目代码提问，或生成流程图并点击节点继续提问。也可使用「猜下一步」「考考我」「我来讲一遍」进行练习 |
| 查看 agent 之间的评审 | 评审规则由你和 agent 制定，Workbench 不要求也不控制，仅在[「互审」](#查看评审记录)中集中呈现评审记录 |

支持 **Codex、Claude Code、Kimi Code、Antigravity CLI（agy）**。可用操作取决于工具版本、任务的启动方式和当前状态，已打开的终端可能仅支持查看。原生终端为可选组件，参见[功能差异与适配版本](docs/setup.md#已有的电脑会话)。

### 快速开始

环境要求为 **Windows 11 x64**、Git 和 [uv](https://docs.astral.sh/uv/getting-started/installation/)。运行示例任务需要在本机安装并登录 Codex CLI。「学习」中的讲解、流程图、学习地图和出题，以及下达任务时自动选择项目和工具，均使用 Claude Code。使用云端模型会消耗你自己的额度，相关代码和任务内容会发送给对应厂商，请仅使用可以提供给对方的数据。

在 PowerShell 中执行以下命令。首次运行时，默认项目根目录为仓库中的 `examples`。示例任务会修改其中的文件，建议使用全新克隆的仓库。

```powershell
git clone https://github.com/lratusa/Workbench.git
Set-Location Workbench
uv sync --locked --python 3.12
uv run --locked python -m workbench setup --desktop
uv run --locked python -m workbench run
```

启动后访问 [127.0.0.1:18473](http://127.0.0.1:18473)，登录口令保存在 `setup` 提示的私有文件中。界面默认为英文，可在登录页或「Settings」中切换为中文。仅在本机使用时，无需配置网络。

**示例任务**　示例项目「周六羽毛球」的[报名表](examples/周六羽毛球/报名表.csv)中有三条“小林”，编号分别为 `021`、`057`、`021`。选择该项目和 Codex，发送[教程中的第一条要求](docs/demo.md)，任务运行期间，在「PC 项目」中打开该任务，使用「立即插话」补充[第二条要求](docs/demo.md)，按编号去重。如果本轮已结束，则作为后续要求发送。完成后查看返回的签到表，确认 `021` 和 `057` 两位小林均已保留。

**关于 `--desktop`**　该参数允许 Workbench 读取本机的 agent 会话记录，仅显示所选项目目录内的会话，所有已登录的手机均可查看。默认目录中只有示例项目。

- 如不需要，安装时省略该参数即可。如已启用，请先停止 Workbench，运行 `uv run --locked python -m workbench setup --no-desktop` 后重新启动。已写入本地历史的内容会保留。
- 关闭后仍可派发任务，但「学习」的时间线不再显示 agent 的说明和执行的命令。
- 时间线支持逐步查看 Claude Code 和 Codex，其他工具仅显示文件改动。

**通过手机访问**　电脑需保持开机。请使用自己的 Tailscale 私有网络和 Serve，按照[连接步骤](docs/setup.md#手机连接)启用。服务默认仅监听本机，请勿将端口暴露到公网。接入自己的项目前，请先阅读[目录选择说明](docs/setup.md#自己的项目)。

### 查看评审记录

评审由谁负责、进行几轮、以什么标准通过，均由你和 agent 约定，例如写入 `AGENTS.md` 或技能文件。Workbench 不要求评审，也不控制评审，只负责呈现过程。打开「PC 项目 → 互审」，可以按轮次查看已识别的评审记录。

目前可识别两种形式，其他形式可能无法显示。

- 通过下述技能派发的任务。
- 启用 `--desktop` 后，Codex 会话按 `.cache/codex_review_日期` 约定保存的往来文件。

尚未建立评审规则时，可以使用仓库附带的技能，用于指导 Claude Code 派发任务并评审结果。在仓库目录中执行以下命令，电脑上需要有 `python` 命令（3.9 或更高版本）。

```powershell
$to = Join-Path $HOME ".claude\skills"
New-Item -ItemType Directory -Force -Path $to | Out-Null
Copy-Item -Recurse -Force skills\directing-codex $to
```

保持 Workbench 运行，在你的项目文件夹中打开 Claude Code，并发送以下要求。

> 让 codex 编写 tally.py，统计投票.csv 中每本书的票数。由你评审，实际运行确认无误后再通过，有问题则退回修改。

Claude Code 会写明要求并派发任务，在对方提交后检查改动、实际运行，再决定退回或通过。你可以在手机上查看全过程并随时补充意见，意见不一致时以你的意见为准。执行任务的 agent 也可以换成 Kimi、Gemini（通过 Antigravity CLI）或另一个 Claude。如已自定义 `WORKBENCH_DATA`，请在打开 Claude Code 之前设置相同的值。

**本地模型**　在 Codex CLI 的 `config.toml` 中配置本地服务和默认模型，Workbench 派发任务时会沿用该配置，网页端暂不支持临时切换模型。使用本地模型处理复杂任务时，建议逐项核对要求是否落实，也可以由另一个 agent 评审。

### 常见场景

| 场景 | 手机端操作 |
| --- | --- |
| 任务开始后需要补充条件 | 在「任务」中选择「中断本轮并发送」或「本轮结束后发送」。在「PC 项目」中，当前轮次支持插话时，也可以使用「立即插话」 |
| 任务长时间没有响应 | 查看待回答的提问，以及连接往返时间、网络流量、CPU、内存和可用的 GPU 指标 |
| 需要收发截图或文件 | 在原任务中发送附件。返回的表格、图片等文件可以预览和保存 |
| 执行方向有误 | 使用「停止本轮」中止当前执行。如需结束由 Workbench 接管的整个会话，请核对所选会话后再确认「关闭 CLI」 |
| 需要理解代码改动 | 在「学习」中针对项目提问，点击行号查看源代码，也可以生成学习地图，查看核心概念、学习路径和建议阅读的文件 |
| 某个 agent 中途失败 | 点击「再试一次」时选择另一个 agent，此前的要求和进展会一并提供 |

### 开发与反馈

```powershell
uv run --locked python -m pytest -q
```

`workbench/` 包含任务管理和手机网页，`teach_me/` 为学习模块，`terminal/` 为可选的 Windows 终端适配器。反馈问题时，请附上工具版本、启动方式和脱敏后的复现步骤，请勿上传口令、私人会话或整个数据目录。

Workbench 面向单一用户。获得控制权的设备可以通过电脑上的工具修改文件和执行命令，使用前请阅读[安全说明](SECURITY.md)。

作者李锐（Raymond R. Li）。代码采用 [MIT 许可证](LICENSE)，打包的第三方资源适用[各自的许可证](THIRD_PARTY_NOTICES.md)。
