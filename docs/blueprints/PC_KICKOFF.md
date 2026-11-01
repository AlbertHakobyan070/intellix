# Moving to the PC: cold kick-off of the first build session

This page covers how to take this repository from the cloud session to Claude Code on the owner's Windows 11 PC,
set Claude Code up so a milestone runs with as few interruptions as possible, and start M0. The facts about Claude
Code were checked against code.claude.com on 2026-11-01. A few points could not be confirmed from the docs and are
marked "unverified" where they appear.

## 1. Prerequisites (once, about 30–60 minutes)

| Item | How | Check |
|---|---|---|
| Git for Windows | <https://git-scm.com/download/win> (Claude Code's Bash tool uses Git Bash) | `git --version` |
| Claude Code ≥ 2.1.233 (auto mode on native Windows needs it) | PowerShell: `irm https://claude.ai/install.ps1 \| iex`, then open a new terminal | `claude --version` |
| Sign-in | `claude`, then `/login` with the claude.ai account that has MAX (Remote Control needs a claude.ai login, not an API key) | `/status` |
| uv + Python 3.12 | `powershell -c "irm https://astral.sh/uv/install.ps1 \| iex"`, then `uv python install 3.12` | `uv --version` |
| Node.js LTS | <https://nodejs.org> (used for `node --check` on the workflow scripts) | `node --version` |
| WSL2 + Docker | `wsl --install`, then Docker Desktop with the WSL2 engine. M0 itself measures Docker Desktop against Docker Engine in a WSL2 distro, so either is fine to start | `docker run --rm hello-world` |
| The `A:` drive | `mkdir A:\DS_Agents` | — |
| Power | Settings → System → Power: **Sleep = Never** while a milestone runs; keep the terminal open | — |
| Optional for M0 spike 4 | Noetrix running (`127.0.0.1:8053`) and ARGUS reachable, if the spike should measure them now | — |

## 2. Get the code onto the PC

```powershell
cd A:\DS_Agents
git clone https://github.com/AlbertHakobyan070/DS-multi-agents app
cd app
git checkout main
git pull
```

`main` must contain everything first. The cloud work is merged through pull requests from
`claude/clever-hamilton-bfq6bh`, and any open one should be merged before the clone.

Then:

```powershell
uv venv --python 3.12 .venv
$env:VIRTUAL_ENV=".venv"; uv pip install -e ".[dev,checks]"
uv run pytest -q
uv run pytest -q skills
copy .env.example .env
```

The first test run reports 65 passed and the second 98 passed. Fill `.env` later; M0 needs no API keys. The Telegram
token and provider keys are only needed from M2. Never paste keys into a prompt.

## 3. Claude Code settings for low-intervention runs

**User settings** in `%USERPROFILE%\.claude\settings.json`. Auto mode is only honoured here, never in a project
file. Merge these keys into the file if it already exists:

```json
{
  "permissions": {
    "defaultMode": "auto",
    "allow": ["Workflow"],
    "deny": ["Read(**/.env)", "Read(**/.env.*)"]
  },
  "ultracode": true,
  "env": { "CLAUDE_CODE_EFFORT_LEVEL": "max" }
}
```

- `auto`: a safety classifier reviews each action instead of asking you. It is the recommended mode for unattended
  work. Do **not** use `bypassPermissions` or `--dangerously-skip-permissions` on this PC: it holds your secrets and
  your `A:` data, and the docs reserve that mode for isolated containers or VMs.
- `"Workflow"` lets the saved workflows start without a prompt.
- `"ultracode": true` makes every session plan and verify with workflows.
- The env line keeps effort at max across restarts. That this works from the settings file is unverified, so check
  with `/status`. Otherwise pass `--effort max` on the command line (§5).

**Project settings.** Copy [`claude-settings.recommended.json`](claude-settings.recommended.json) to
`.claude\settings.json` in `A:\DS_Agents\app`. It pre-approves tests, lint, `git add` and `git commit`, and
`docker compose` reads, and it makes `.env` unreadable. Allow rules apply after you trust the folder on the first
start.

**Inside the first session**, set these once:

- `/config` → **Dynamic workflow size** (`workflowSizeGuideline`) = **large**. The default, medium, is fewer than 10
  agents; `build-milestone` fans out more.
- `/hooks` → check that no old hooks interfere.

**Notifications** (optional): a `Notification` hook in user settings with the matcher `permission_prompt` shows a
toast when Claude waits for you. Use a non-blocking toast; a PowerShell MessageBox would block the hook until you
dismiss it.

## 4. Watch and approve from the phone (Remote Control)

Start the session with Remote Control (§5), or run `/remote-control` inside it. The first time, the terminal asks
`Enable Remote Control? (y/n)`; answer once. Then open the session in the Claude iOS or Android app or at
claude.ai/code. Answering permission prompts from the phone is likely but unverified, so test it on the first
prompt.

## 5. Start M0

```powershell
cd A:\DS_Agents\app
git switch -c milestone/M0
claude --model opus --effort max --permission-mode auto --remote-control "DS Agents M0"
```

Then paste the M0 kickoff from [`SESSION_RUNBOOK.md`](SESSION_RUNBOOK.md) §3, with this sentence added at the end:

> Batch every step that needs my hands (phone WebView tests, a reboot, Docker Desktop settings) into one list at the
> end instead of stopping for each; keep going with everything else.

**What will still pause the run, and why that is fine:**

- **Auto-mode safety stops.** After 3 consecutive or 20 total blocked actions, auto mode falls back to asking. Approve
  from the phone, and check `/permissions` → "Recently denied".
- **Usage limits.** An interactive session waits for the limit to reset and then continues on its own. Workflows do
  too, if the reset is within 24 hours. Headless `claude -p` runs do **not** wait (their agents fail), so run
  milestones interactively.
- **Steps that need you.** The M0 phone tests and the reboot spike.

**Afterwards:** the session commits locally. You push and open the PR:

```powershell
git push -u origin milestone/M0
```

The next milestone starts in a **fresh** session with its own kickoff prompt (runbook §3).

## 6. Do you need anything else?

- **No extra kickoff document.** `CLAUDE.md` loads automatically, the eight subagents in `.claude/agents/` and the
  four workflows in `.claude/workflows/` are found by name, and the runbook has a kickoff prompt per milestone.
- **Contribution log.** It stays local per [`PUBLIC_RELEASE.md`](PUBLIC_RELEASE.md); nothing to do now.
