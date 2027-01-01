# Workbench

Run several coding agents on your own Windows PC and follow them by project folder, from a phone browser. The **Learn** tab lists what Claude Code and Codex said, which commands they ran and which files they changed, and explains any step you tap. When your agents review each other, you can read that exchange too. Away from the desk you can still add a requirement, answer a question or pick up a file.

[Watch the film](https://github.com/lratusa/Workbench/releases/download/v0.1.0/workbench-film-en.mp4) · [Chinese README](../README.md)

[![Film cover: an agent said everything checks out, then the script crashed](media/film-en.jpg)](https://github.com/lratusa/Workbench/releases/download/v0.1.0/workbench-film-en.mp4)

> Filmed on a real iPhone and in real PowerShell. Claude Code and a local model connected through Codex CLI did the work. A script did the tapping, waits were cut and some parts are sped up. The player names are made up.

## Why folders

| You want to | In Workbench |
| --- | --- |
| Use agents from several vendors in one project | **PC projects** lists sessions and tasks by folder, so there is no switching between apps |
| See how agents review each other | You and your agents set the rules. Workbench neither requires nor controls reviews. It collects the exchange under [**Reviews**](#follow-a-review) |
| Use a local model | Point the CLI at your local server, then send it tasks as usual |
| Know what the agent really did | The **Learn** timeline, with **Explain step** on each entry. Ask for a diagram of the code and tap a box to go deeper. For tasks sent from Workbench, each round's changes are measured from the files, not taken from the agent's report |

## Local quick start

Use Windows 11 x64 with Git, [uv](https://docs.astral.sh/uv/getting-started/installation/) and a supported CLI already signed in. For the demo use Codex CLI. Learn and automatic routing require Claude Code. The interface opens in English. Switch to 中文 on the sign-in page or in **Settings**. Model usage is billed to your accounts.

```powershell
git clone https://github.com/lratusa/Workbench.git
Set-Location Workbench
uv sync --locked --python 3.12
uv run --locked python -m workbench setup --desktop
uv run --locked python -m workbench run
```

Open [the local app](http://127.0.0.1:18473). Sign in with the passcode stored at the private path printed during setup. The default project root contains only the examples. Use a fresh checkout because the sample task will edit its files.

`--desktop` lets Workbench read the agents' session logs on this PC. It shows only those that belong to the chosen project root, and any signed-in phone can see them. The default root contains only the examples. Leave it out if you prefer. To turn it off later, stop Workbench, run `uv run --locked python -m workbench setup --no-desktop` and start it again. Anything already saved to the local history stays. Tasks work without it, but the Learn timeline will not show what agents said or ran. The timeline shows Claude Code and Codex step by step, and only file changes for other tools.

On **Tasks**, select the sample project **周六羽毛球** (Saturday badminton) and **Codex**. Ask it to fix `roster.py` so repeated registrations only count once and return both CSV files. In a second browser session open **PC projects** and find the same running task. Send “Deduplicate by player ID. Keep both players named 小林.” using **Send now**. If the turn has finished, send a follow-up instead. Six rows should become five, keeping IDs `021` and `057`. Open **Learn** and ask why both players were kept. Tap a line reference to check the answer.

An [earlier recording](demo.md) walks through this example in the Chinese interface. It uses fictional test data, a real Codex task and a real Claude Code answer. It was captured with two Chromium contexts connected to one local server, including a mobile viewport. Waiting is shortened. It does not measure performance over a cellular connection. Adding a requirement, saving a file and asking in Learn were later tried on a real iPhone over Tailscale.

## Follow a review

Who reviews whom, for how many rounds and what counts as done is up to you and your agents, for example in `AGENTS.md` or a skill. Workbench does not require reviews and does not control them. It helps you find them. **PC projects → Reviews** lists the exchanges it recognises, round by round. It knows work handed over with the skill below and, with `--desktop` on, the exchange files a Codex session leaves under `.cache/codex_review_<date>`. Other arrangements may not be listed.

If you have no rules yet, start with the skill in this repository. It teaches Claude Code to hand over work and review it. Run this in the repository folder. You need a `python` command, 3.9 or later.

```powershell
$to = Join-Path $HOME ".claude\skills"
New-Item -ItemType Directory -Force -Path $to | Out-Null
Copy-Item -Recurse -Force skills\directing-codex $to
```

Keep Workbench running, open Claude Code in your own project folder and say, for example, “Have codex write tally.py. You review it, run it yourself, and send it back if it is wrong.” You can step in from the phone at any time. If you and the reviewer disagree, your word counts. The worker can also be Kimi, Gemini (through Antigravity CLI) or another Claude. If you use a custom `WORKBENCH_DATA`, set it before opening Claude Code.

For a local model, configure your local server and default model in the Codex CLI `config.toml`. Workbench uses the CLI's own default. The page cannot switch models yet. Local models miss things more often, so have another agent look over the result.

If a task fails or is stopped, **Try again** can hand it to another agent. Your requests and what was said so far go along with it.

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
- Desktop discovery is on with `setup --desktop` and off with `--no-desktop`. Codex, Claude Code, Kimi Code and Antigravity CLI support different operations. Existing terminals may be read-only. See [adapter versions and optional terminal build](setup.md#可选的原生终端).
- The person controlling a signed-in device may run code and change files with the Windows user's permissions. Project selection is not an OS security boundary. Keep authentication data, uploads and history private. CLI providers may receive project content. Only use data you can share with them.
- Stop the instance and use `uv run --locked python -m workbench passcode` to revoke sessions and passkeys. Do not attach private logs or credentials to issues.

Run tests with `uv run --locked python -m pytest -q`. By Raymond R. Li (李锐), [MIT](../LICENSE) · [Third-party notices](../THIRD_PARTY_NOTICES.md).
