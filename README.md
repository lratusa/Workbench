# Workbench

**电脑上的 Codex 还在跑，手机上就能补一句。** 看进度、答问题、发截图、取回文件。想知道它改了哪里，打开「学习」，从讲解跳到项目里的那几行代码。

A mobile web interface for coding agents on your own Windows PC. Follow a running task, steer a supported turn and read the code behind the result.

[看 66 秒实录](https://github.com/lratusa/Workbench/releases/download/v0.1.0/workbench-demo.mp4) · [复现视频里的小例子](docs/demo.md) · [手机连接和桌面会话](docs/setup.md) · [English](docs/en.md)

[![在手机上给同一轮 Codex 补充要求，核对签到表，点开讲解里的代码行](docs/media/workbench.png)](https://github.com/lratusa/Workbench/releases/tag/v0.1.0)

报名表有三条“小林”，编号是 `021`、`057`、`021`。先让 Codex 改脚本，等它跑起来再告诉它按编号去重。最后打开手机上收到的表看一眼，两个小林还在吗？[查看原表](examples/周六羽毛球/报名表.csv)

> 视频用同一台电脑上的桌面和手机浏览器视口录制。实际调用 Codex 和 Claude Code，剪短了等待。这次没有用实体手机跨网实测。

## 在电脑上试一次

准备一台 **Windows 11 x64** 电脑、Git 和 [uv](https://docs.astral.sh/uv/getting-started/installation/)。要跑上面的任务，先在本机装好并登录 Codex CLI。「学习」单独用 Claude Code，使用模型会消耗自己的额度。

在 PowerShell 里运行。第一次默认只看仓库里的 `examples`，请用干净的克隆体验，任务会修改示例文件。

```powershell
git clone https://github.com/lratusa/Workbench.git
Set-Location Workbench
uv sync --locked --python 3.12
uv run --locked python -m workbench setup
uv run --locked python -m workbench run
```

打开 [127.0.0.1:18473](http://127.0.0.1:18473)。界面默认英文，在登录页或「Settings」点「中文」即可切换。用 `setup` 提示的私有文件里的口令登录。选「周六羽毛球」和 Codex，发送[第一条要求](docs/demo.md)。只在本机试用无需配置网络。

**想用手机？** 电脑保持开机。用自己的 Tailscale 私网和 Serve，按[连接步骤](docs/setup.md#手机连接)启用。默认只监听本机，切勿公开端口。要接入自己的项目，请先看[如何选目录](docs/setup.md#自己的项目)。

## 什么时候用

| 碰到的事 | 在手机上做什么 |
| --- | --- |
| 走开后才想起一个条件 | 「立即插话」给支持的当前轮次。「排队」留给下一轮 |
| 跑了很久没动静 | 看待答提醒、连接往返时间、上下行流量、CPU、内存和可用的 GPU 指标 |
| 想把问题说清楚 | 给原任务发截图或文件，预览并保存返回的表格、图片等 |
| 发现方向错了 | 「停止本轮」。需要结束整个可控会话时，核对目标再确认「关闭 CLI」 |
| 想弄懂这次改动 | 「学习」里针对项目提问，点行号看源码，也可生成学习地图 |

支持 **Codex、Claude Code、Kimi Code、Antigravity CLI（agy）**。操作取决于版本、任务的启动方式和当前状态。已有终端可能只能查看。原生终端是可选组件，[查看区别和版本](docs/setup.md#已有的电脑会话)。

## 开发与反馈

```powershell
uv run --locked python -m pytest -q
```

`workbench/` 是任务和手机网页，`teach_me/` 是学习模块，`terminal/` 是可选的 Windows 终端适配器。发现问题请附工具版本、启动方式和脱敏后的复现步骤。请勿上传口令、私人会话或整个数据目录。

单人自用。获得控制权的设备可以借助电脑上的工具改文件、执行命令。先读[安全说明](SECURITY.md)。代码采用 [MIT](LICENSE)，打包的第三方资源沿用[各自的许可](THIRD_PARTY_NOTICES.md)。
