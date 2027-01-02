# 连接手机与电脑

返回 [README](../README.md) · [试一条真实任务](demo.md) · [数据与权限](../SECURITY.md)

## 自己的项目

先按 README 克隆仓库并完成 `uv sync --locked --python 3.12`。以下命令都在仓库根目录的 PowerShell 里运行。运行设置或换口令前，先让任务结束，然后按 Ctrl+C 退出当前实例。

`--root` 接受**多个可信项目的父目录**，下一级子目录会显示为项目。不要选整个硬盘或用户主目录。请把工作台数据放在项目树外，只允许本人访问。首次运行默认使用 `%LOCALAPPDATA%\Workbench` 和示例项目。如果先前已经用示例配置过，请给真实项目分配新的数据目录，保留两套记录。

```powershell
$env:WORKBENCH_DATA = Join-Path $env:LOCALAPPDATA "Workbench-Projects"
uv run --locked python -m workbench setup --root "D:\Code"
uv run --locked python -m workbench run
```

用你现有的项目父目录替换 `D:\Code`。新开 PowerShell 窗口后要再次设置同一环境变量。切回示例时用原来的窗口，或在新窗口里使用默认数据目录。重复执行 `setup` 只更改显式指定的选项。已记录的根目录若已移动或改名，也请另选数据目录以隔离历史记录。

## 手机连接

只面向**同一位使用者**的可信设备。工作台能操作电脑，会话和文件有隐私。不要直连公网、做路由器端口映射或启用 Funnel。

1. 电脑和手机都登录自己的 Tailscale，使用相同身份。电脑上先运行 `tailscale serve status`，确认默认 HTTPS 入口空闲。以下过程假设使用机器的专用 HTTPS 根路径。已有站点时不要覆盖，优先保留原服务。
2. 在配置工作台的窗口停止当前实例，运行下方命令。按 Tailscale 提示完成所需的 HTTPS 配置。开启或更换远端身份会轮换口令并使旧登录失效。
3. 手机上启用 Tailscale，在浏览器里打开 `setup` 输出的 `https://…ts.net/` 完整地址。用电脑上 `passcode.txt` 里的新口令登录。不要把该文件同步到手机或发到聊天里。

```powershell
uv run --locked python -m workbench setup --tailscale
tailscale serve --bg http://127.0.0.1:18473
uv run --locked python -m workbench run
```

远端限官方 [Tailscale Serve](https://tailscale.com/docs/features/tailscale-serve) 的本机反代和同一登录身份。无登录身份的带标签设备不适用。`--bg` 保存的是 Serve 配置，电脑重启后还要启动 Workbench。关掉远端时停服，执行 `uv run --locked python -m workbench setup --no-tailscale`，按 [Serve CLI 文档](https://tailscale.com/docs/reference/tailscale-cli/serve) 仅移除本次添加的入口，再重启工作台。请勿重置机器上已有的其它路由。

## 已有的电脑会话

默认只显示 Workbench 自己管理的任务。用 `uv run --locked python -m workbench setup --desktop` 开启桌面发现，再执行 `run`。工作台会检查本机进程和 CLI 记录，显示所选项目树内的兼容会话。「学习」也可关联该项目的本机日志。`--no-desktop` 关闭发现，已经写入本地历史的内容会保留。

| 场景 | 预期行为 |
| --- | --- |
| 从工作台发起的 Codex 任务 | 若工具确认当前轮次，支持插话。排队在下一轮处理，停止和关闭是不同操作 |
| 从工作台发起的 agy 任务 | agy 自行审查每一步操作，需要确认时会停下来等待。手机上显示「待确认」，点开可查看完整内容，选择「拒绝」或「允许这一次」。需要支持 `agy acp` 的版本，已测试 1.6.7 |
| 已经打开的 CLI | 识别到会话后可看记录。能否发送、回答、打开终端或关闭，看当前可用操作。只读时请回到原窗口 |
| 手机发送附件 | 给支持的目标发送，电脑项目中可能留下 `.wb-inbox/`。别把它提交进自己的 Git 仓库 |
| iPhone 看图 | 点缩略图或图片名，在预览里点图可以放大。点左上角「返回」回到原来的消息或文件列表，电脑任务会继续运行 |
| iPhone 保存文件 | 点「保存或分享」，在系统菜单里选「存储到文件」。超过 100 MiB 或系统不支持分享时，可点「复制下载地址」，在已登录工作台的 Safari 中粘贴下载。地址可能包含文件名，请勿转发 |
| 项目同时有多个会话 | 核对项目和会话尾号。桌面发现开启后，如果已有同项目会话或扫描未完成，新建可能会被拒绝 |
| 切换中英文 | 默认英文。登录页和「设置」里可以切换，每个浏览器各自记住。电脑会话窗口右上角有自己的按钮，文字终端用 `:lang zh` 或 `:lang en`。只换界面文字，草稿、消息、文件名和终端输出保持原样。之后的「学习」讲解会用所选语言，旧讲解不翻译 |
| 「学习」 | 按需调用 Claude Code，默认用 Sonnet。点可用的行号看当前文件。若已经修改过代码，行号可能变化 |
| 电脑状态 | 往返时间包含浏览器和服务处理时间。流量是采样期间整台电脑的传输速率，无法据此测得宽带上限。无可用 GPU 数据时显示空值 |

### 从手机操作电脑上已有的窗口

在「PC 项目」选中会话，先对照项目、工具和编号，再点「终端」。只有能核对当前前台窗口时，工作台才提供按键。

- **回答 Codex 排队问题**　点「打开待答问题」，用 ↑ 或 ↓ 选答案，核对选中项后按「回车」。若题目本身提供返回快捷键，可点「回到输入框」暂时收起它。
- **给正在工作的 Claude 补一句**　点「输入」后先看电脑输入框的回显，再点「回车」。Claude 可能先显示 Queued。消息已进入它的队列，不用再输一遍。只有当 Claude 明确显示 `ctrl+x ctrl+s to send now`，且手机输入框为空时，才能点「立即发送排队消息」。确认前先看队列里的内容，立即发送可能打断正在做的事。点「刷新」只会查看最新画面。
- **画面有变化**　「暂停刷新」只暂停定时刷新。按键后仍会短暂读取最新画面。若新问题、输入内容或窗口变了，工作台会拦下旧按键。看到「未发送」时，核对新画面后可以手动再按。看到「未确认」时，先查回执和终端，避免重复提交。

### 可选的原生终端

仅需要新开双控窗口时使用。需要 Rust stable、Windows MSVC 构建工具和 Windows SDK。在默认端口 `18473` 启用桌面发现。第一次安装可运行下面的命令。构建产物留在本机。

```powershell
cargo test --locked --manifest-path terminal/Cargo.toml
cargo build --release --locked --manifest-path terminal/Cargo.toml
$data = if ($env:WORKBENCH_DATA) { $env:WORKBENCH_DATA } else { Join-Path $env:LOCALAPPDATA "Workbench" }
$bin = Join-Path $data "terminal"
New-Item -ItemType Directory -Force -Path $bin | Out-Null
Copy-Item -LiteralPath "terminal\target\release\workbench-terminal.exe" -Destination (Join-Path $bin "Workbench-Terminal.exe")
& (Join-Path $bin "Workbench-Terminal.exe") --doctor
```

新双控窗口的适配器检查版本、进程、项目与窗口状态。当前匹配的版本为 Codex CLI 0.180.0、Claude Code 2.1.358、Kimi Code 2.5.1、Antigravity CLI 1.6.6。版本匹配也需要会话本身允许操作。不要为通过检查而降级软件。

普通任务查找 PATH 上的工具或已知的本机安装目录。[Claude Code](https://code.claude.com/docs/en/setup) 支持原生安装和 npm 的 Windows 二进制入口。可选原生终端只认限定的目录，包括用户 `.local\bin` 中的 Claude、`%LOCALAPPDATA%\agy\bin` 中的 agy，以及 npm 的用户目录、Program Files 的 nodejs 目录、用户目录下的 anaconda3。自定义 Node 版本管理器或多版本并存时，识别结果可能不同。原生终端不可用时仍可使用普通任务。

### 可选的桌面控制台（Windows）

不想每次在 PowerShell 里启停时，在仓库根目录运行下面的命令打开一个小面板（控制台窗口隐藏）：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\workbench-control.ps1
```

想在桌面放快捷方式（双击打开面板，不显示控制台窗口），运行一次下面的命令：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\workbench-control.ps1 -Shortcut
```

面板显示服务状态（运行中 PID / 未运行），提供「启动」「停止」「打开界面」；「设置」区可改桌面发现（`scan_desktop`）、最大并行任务数（`max_parallel`，1–8）和单任务超时（`job_timeout`，0.5–24 小时），「保存设置」经确认后重启服务生效；「当前配置」只读显示项目根目录、端口和口令文件位置；「登录口令」可显示/复制口令，或重置口令（旧登录全部失效，需用新口令重新登录）。界面文字随系统语言（中文/英文），可用 `-Lang zh` 或 `-Lang en` 指定。

面板和 `setup` 用同一个数据目录：`-DataFolder <路径>` 优先，其次环境变量 `WORKBENCH_DATA`，都没有时用 `%LOCALAPPDATA%\Workbench`。快捷方式会保存创建时的数据目录，双击时不再依赖环境变量；要为另一个数据目录建快捷方式，带上 `-DataFolder` 重新运行 `-Shortcut`。端口、项目根目录和设置项随 `config.json` 刷新显示；在面板里改过设置但未保存时，这些改动不会被刷新覆盖。

面板只把确认由本目录、本数据目录启动的 Workbench 进程当作「运行中」：进程链里包含 `-m workbench run` 且程序位于本仓库目录，并且该进程通过 `GET /api/instance` 报告的 `data_dir` 与本面板的数据目录一致。端口被其他程序占用、或被另一个数据目录的 Workbench 占用时，面板都会提示占用并禁用启动/停止，不会去动它。面板查不到进程信息时不会把结果当作占用缓存下来，下一次刷新会重查。「停止」前先确认，并且只结束服务进程本身：正在运行的任务和已打开的双控窗口会继续运行，重新启动服务后可继续查看（任务本来就设计为服务重启后存活，见 `workbench/jobs.py` 开头说明）。重启后，运行中的任务按新的 `job_timeout` 重新计算，调小超时可能提前结束正在运行的任务。

「重置口令」在停服前先检查 `uv` 和配置文件；重置失败时，若服务原先在运行会重新启动它；重置成功但没能重启时会提示手动点「启动」。「保存设置」在停止服务失败时会如实提示，不会继续重启。

脚本也支持命令行：`-Status`（打印 `running <pid>`、`stopped`、`port-in-use <pid>` 或 `other-data <pid>`）、`-Start`、`-Stop`、`-Apply "1,3,3"`（依次为桌面发现 0/1、最大并行任务数、超时小时），都可带 `-DataFolder <路径>`。用面板「启动」拉起的是隐藏的后台进程，不继承调用方的输出管道，关闭面板窗口不会停止服务，请用「停止」按钮。

## 常见问题

- **端口被占用**　先确认原实例是否还在运行。新配置可用 `setup --port 18474`，浏览器和 Serve 上游也要改用对应端口。「学习」与主界面共用端口，无需再启动第二个服务。
- **口令丢失或设备丢失**　停止实例后运行 `uv run --locked python -m workbench passcode`，使旧会话和通行密钥失效，再启动。新口令文件只留在私有目录。
- **自动选择工具失败**　自动路由依赖 Claude Code。只装 Codex 时，请明确选择项目和工具。
- **已发送，没看到回应**　先检查任务里的发送状态和最新对话。网络断开时结果可能暂时未知，刷新确认后再决定是否重试。
- **中断后发现更正没发出去**　如果原任务显示“已保留”消息，在同一任务里保留原工具，点一次「再试一次」。启动前会重新检查项目，通过后会按顺序带上未启动的消息。已执行的操作不会撤销。若仍有另一个窗口在改同一项目，请先核对它的进度。
- **学习打不开或无法回答**　确认已登录、项目仍在所选目录中、电脑上 Claude Code 能单独使用。学习模块与工作台同源，不要求额外开放端口。
