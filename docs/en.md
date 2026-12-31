# Workbench

Use a phone browser to follow the coding agents running on your Windows PC. Add a requirement to an active Codex turn, queue the next task, respond to a question or pick up a file. The **Learn** tab lets you ask Claude Code about a project and tap line references to inspect the source.

[Watch a 66-second recording](https://github.com/lratusa/Workbench/releases/download/v0.1.0/workbench-demo.mp4) · [Chinese README](../README.md)

![Send a correction, check a file and jump to its source](media/workbench.png)

## Local quick start

Use Windows 11 x64 with Git, [uv](https://docs.astral.sh/uv/getting-started/installation/) and a supported CLI already signed in. For the demo use Codex CLI. Learn and automatic routing require Claude Code. The interface opens in English. Switch to 中文 on the sign-in page or in **Settings**. Model usage is billed to your accounts.

```powershell
git clone https://github.com/lratusa/Workbench.git
Set-Location Workbench
uv sync --locked --python 3.12
uv run --locked python -m workbench setup
uv run --locked python -m workbench run
```

Open [the local app](http://127.0.0.1:18473). Sign in with the passcode stored at the private path printed during setup. The default project root contains only the examples. Use a fresh checkout because the sample task will edit its files.

On **Tasks**, select the sample project **周六羽毛球** (Saturday badminton) and **Codex**. Ask it to fix `roster.py` so repeated registrations only count once and return both CSV files. In a second browser session open **PC projects** and find the same running task. Send “Deduplicate by player ID. Keep both players named 小林.” using **Send now**. If the turn has finished, send a follow-up instead. Six rows should become five, keeping IDs `021` and `057`. Open **Learn** and ask why both players were kept. Tap a line reference to check the answer.

The [recording](demo.md) shows the Chinese interface. It uses fictional test data, a real Codex task and a real Claude Code answer. It was captured with two Chromium contexts connected to one local server, including a mobile viewport. Waiting is shortened. It does not measure performance over a cellular connection.

## Connect a phone

Use only your own trusted devices and account. The app binds to loopback. Never expose it to the public internet. Check `tailscale serve status` first. If an existing service uses the machine’s default HTTPS root, leave it in place. Otherwise, after stopping Workbench, use the same PowerShell window to run the following.

```powershell
uv run --locked python -m workbench setup --tailscale
tailscale serve --bg http://127.0.0.1:18473
uv run --locked python -m workbench run
```

Use [Tailscale Serve](https://tailscale.com/docs/features/tailscale-serve) with the same account on both devices. Open the full HTTPS name printed by setup on your phone and use the new passcode. A change of owner resets sign-ins. Keep the PC and server running.

## Language

Each browser remembers its own choice, and so does the PC window (use its **中文** or **English** button, or `:lang zh` and `:lang en` in the text console). Only Workbench's own labels change. Your drafts, messages, file names and terminal output stay as they are. New Learn answers follow the selected language, including in an existing conversation. Earlier answers are not translated. To get a learning map in the other language, choose **Update the learning map**.

## Your projects and data

- On first setup, `--root "D:\Code"` chooses a parent directory of trusted project folders. To switch roots, set `$env:WORKBENCH_DATA` to a **new private folder outside the project tree**, then configure it. Use the same variable when running that instance. By default data lives under `%LOCALAPPDATA%\Workbench`.
- Desktop discovery is opt-in via `setup --desktop`. Codex, Claude Code, Kimi Code and Antigravity CLI support different operations. Existing terminals may be read-only. See [adapter versions and optional terminal build](setup.md#可选的原生终端).
- The person controlling a signed-in device may run code and change files with the Windows user's permissions. Project selection is not an OS security boundary. Keep authentication data, uploads and history private. CLI providers may receive project content. Only use data you can share with them.
- Stop the instance and use `uv run --locked python -m workbench passcode` to revoke sessions and passkeys. Do not attach private logs or credentials to issues.

Run tests with `uv run --locked python -m pytest -q`. [MIT](../LICENSE) · [Third-party notices](../THIRD_PARTY_NOTICES.md).
