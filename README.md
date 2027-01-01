# Workbench

**几家的 AI agent，按项目文件夹看。** 谁在哪个项目里干活，说了什么，跑了哪条命令，改了哪几行，手机上都能翻，看不懂的当场问。它们互相审稿的来回也找得到。人走开了照样能插话、答题、收文件。

Run several coding agents on your own Windows PC and follow them by project folder, from your phone. See what each of them actually did, and read their reviews of each other.

[看 66 秒实录](https://github.com/lratusa/Workbench/releases/download/v0.1.0/workbench-demo.mp4) · [复现视频里的小例子](docs/demo.md) · [手机连接和桌面会话](docs/setup.md) · [English](docs/en.md)

[![在手机上给同一轮 Codex 补充要求，核对签到表，点开讲解里的代码行](docs/media/workbench.png)](https://github.com/lratusa/Workbench/releases/tag/v0.1.0)

![一家装一个 App，同一个项目散在几处。Workbench 按文件夹把它们放在一起](docs/media/folders.jpg)

## 和一家一个 App 有什么不同

| 你想做的 | 在 Workbench 里 |
| --- | --- |
| 一个项目里用好几家的 agent | 「PC 项目」按文件夹列出会话和任务，不用在几个 App 之间切 |
| 看几家 agent 怎么互相审 | 规矩由你和 agent 定，Workbench 不要求也不控制，只把来回收进[「互审」](#看它们怎么互审) |
| 用自己机器上的本地模型 | 命令行工具接好本地服务就能派活 |
| 知道 AI 到底干了什么 | 「学习」的时间线逐条列出 Claude Code 和 Codex 说的话、跑的命令、改的文件，每步都能点「讲讲这一步」。从 Workbench 派的活，每一轮改了哪几行由程序对比文件得出，不靠 AI 自己汇报 |
| 真正学会 | 「猜下一步」「考考我」「我来讲一遍」，对着你自己项目的代码 |

## 两个小林

报名表有三条“小林”，编号是 `021`、`057`、`021`。先让 Codex 改脚本，等它跑起来再告诉它按编号去重。最后打开手机上收到的表看一眼，两个小林还在吗？[查看原表](examples/周六羽毛球/报名表.csv)

> 视频用同一台电脑上的桌面和手机浏览器视口录制。实际调用 Codex 和 Claude Code，剪短了等待，没有用实体手机。之后另在一台 iPhone 上通过 Tailscale 走过派活后补要求、取回文件和「学习」提问。

## 在电脑上试一次

准备一台 **Windows 11 x64** 电脑、Git 和 [uv](https://docs.astral.sh/uv/getting-started/installation/)。要跑上面的任务，先在本机装好并登录 Codex CLI。「学习」单独用 Claude Code，使用模型会消耗自己的额度。

在 PowerShell 里运行。第一次默认只看仓库里的 `examples`，请用干净的克隆体验，任务会修改示例文件。

```powershell
git clone https://github.com/lratusa/Workbench.git
Set-Location Workbench
uv sync --locked --python 3.12
uv run --locked python -m workbench setup --desktop
uv run --locked python -m workbench run
```

打开 [127.0.0.1:18473](http://127.0.0.1:18473)。界面默认英文，在登录页或「Settings」点「中文」即可切换。用 `setup` 提示的私有文件里的口令登录。选「周六羽毛球」和 Codex，发送[第一条要求](docs/demo.md)。只在本机试用无需配置网络。

`--desktop` 让工作台读取这台电脑上的 agent 会话记录，只显示属于所选项目目录的那些，登录过的手机都能看到。默认目录里只有样例。不想开，安装时就去掉它。已经开了，先停掉工作台，运行 `uv run --locked python -m workbench setup --no-desktop` 再启动，已写入本地历史的内容会保留。关着也能派活，只是「学习」的时间线里看不到 agent 说的话和跑的命令。时间线能细看 Claude Code 和 Codex，别的工具只显示改了哪些文件。

**想用手机？** 电脑保持开机。用自己的 Tailscale 私网和 Serve，按[连接步骤](docs/setup.md#手机连接)启用。默认只监听本机，切勿公开端口。要接入自己的项目，请先看[如何选目录](docs/setup.md#自己的项目)。

## 看它们怎么互审

谁审谁，审几轮，怎样算通过，由你和 agent 自己定，比如写在 `AGENTS.md` 或技能文件里。Workbench 不要求互审，也不控制它，只负责让你找得到过程。打开「PC 项目 → 互审」，认得出的往来按轮列在那里。它认得下面这个技能派出去的活，开着 `--desktop` 时也认得 Codex 会话按 `.cache/codex_review_日期` 约定留下的往来文件。其他审法可能列不出来。

还没有自己的规矩，可以先用仓库里带的这个技能，它教 Claude Code 怎么派活、怎么审。在仓库目录里运行，电脑上要有 `python` 命令（3.9 以上）。

```powershell
$to = Join-Path $HOME ".claude\skills"
New-Item -ItemType Directory -Force -Path $to | Out-Null
Copy-Item -Recurse -Force skills\directing-codex $to
```

保持 Workbench 运行，在你的项目文件夹里打开 Claude Code，直接说：

> 让 codex 写一个 tally.py，统计投票.csv 里每本书几票。你来审，自己跑过再通过，不对就打回去。

它写好要求派出去，等对方交活，读改动、自己跑，再决定打回还是通过。你在手机上能看，也能插话，意见不一致时以你的为准。干活的一方还可以换成 Kimi、Gemini（通过 Antigravity CLI）或另一个 Claude。自定义过 `WORKBENCH_DATA` 的，打开 Claude Code 前先设成同一个值。

**本地模型**　在 Codex CLI 的 `config.toml` 里配好本地服务和默认模型，Workbench 派活时会沿用。网页上暂时不能临时换模型。本地模型更容易漏事，最好让另一个 agent 看一遍。

## 什么时候用

| 碰到的事 | 在手机上做什么 |
| --- | --- |
| 走开后才想起一个条件 | 「立即插话」给支持的当前轮次。「排队」留给下一轮 |
| 跑了很久没动静 | 看待答提醒、连接往返时间、上下行流量、CPU、内存和可用的 GPU 指标 |
| 想把问题说清楚 | 给原任务发截图或文件，预览并保存返回的表格、图片等 |
| 发现方向错了 | 「停止本轮」。需要结束整个可控会话时，核对目标再确认「关闭 CLI」 |
| 想弄懂这次改动 | 「学习」里针对项目提问，点行号看源码，也可生成学习地图 |
| 一家干到一半失败了 | 点「再试一次」时换另一家，前面做到哪里会一并告诉它 |

支持 **Codex、Claude Code、Kimi Code、Antigravity CLI（agy）**。操作取决于版本、任务的启动方式和当前状态。已有终端可能只能查看。原生终端是可选组件，[查看区别和版本](docs/setup.md#已有的电脑会话)。

## 开发与反馈

```powershell
uv run --locked python -m pytest -q
```

`workbench/` 是任务和手机网页，`teach_me/` 是学习模块，`terminal/` 是可选的 Windows 终端适配器。发现问题请附工具版本、启动方式和脱敏后的复现步骤。请勿上传口令、私人会话或整个数据目录。

单人自用。获得控制权的设备可以借助电脑上的工具改文件、执行命令。先读[安全说明](SECURITY.md)。作者李锐（Raymond R. Li），代码采用 [MIT](LICENSE)，打包的第三方资源沿用[各自的许可](THIRD_PARTY_NOTICES.md)。
