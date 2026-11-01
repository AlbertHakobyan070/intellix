# Public release checklist

> **Do not run any of this until the owner explicitly asks for a public release.** `AlbertHakobyan070/DS-multi-agents`
> stays **private** (verified private on 2026-11-01). No public clone, fork or mirror is to be created, pushed or
> made visible by a build session; sessions only push to the private repository.

The owner's instruction (2026-11-01): a **public** variant of this repository carries no AI-assistant signatures or
contribution markings in its git history. The record of which model and session wrote what is kept **locally** on
the owner's Windows 11 PC, not in the public repository.

Until then, the private working repository keeps the trailers as they are, so the local log can be built from them.

## 1. Before stripping: save the contribution log locally

Run this in the private clone on the PC. `CONTRIBUTIONS.local.md` is gitignored and never pushed.

```bash
git log --reverse --date=short --format='## %h · %ad · %s%n%n%b' \
  | awk '/^## /{print; next} /Co-Authored-By: Claude|Claude-Session:/{print "- " $0} ' > CONTRIBUTIONS.local.md
```

It lists every commit with its subject and the model and session trailers it carried.

## 2. Make the public copy with clean history

Work on a fresh mirror and never rewrite the private repository.

```bash
git clone --no-local /path/to/DS-multi-agents ds-agents-public && cd ds-agents-public
pip install git-filter-repo
git filter-repo --force --message-callback '
import re
msg = re.sub(rb"(?m)^(Co-Authored-By: Claude[^\n]*|Claude-Session:[^\n]*|🤖 Generated with \[Claude Code\][^\n]*)\n?", b"", message)
return re.sub(rb"\n{3,}", b"\n\n", msg).rstrip() + b"\n"'
```

Verify that nothing remains:

```bash
git log --format=%B | grep -Ei "claude|co-authored-by|anthropic" || echo clean
```

This must print `clean`. Then add the public remote and push.

## 3. Content to review in the public copy (the owner decides each item)

| Item | Where | Default for public |
|---|---|---|
| Private artifact links (`claude.ai/artifact/…`) | `docs/AGENT_STUDIO.md` header | remove; the files themselves are in `docs/mockups/` |
| Session links (`claude.ai/code/session_…`) | commit trailers only (stripped in step 2) | — |
| The design debate transcripts naming the models (Opus 5.5, Fable 5.1) | `docs/debate/` | keep as design history, or move to the local archive |
| Claude Code tooling (`CLAUDE.md`, `.claude/agents/`, `.claude/workflows/`, `docs/blueprints/`) | repository root | keep if the public repo should be buildable with Claude Code; otherwise move to the local archive |
| Personal context (the owner's Noetrix vault, coursework references, ARGUS links) | `docs/research/`, integration docs | review for anything private |
| Secrets | `.env` is gitignored; run `gitleaks detect` on the mirror anyway | must be empty |

## 4. After the release

- **Future commits to the public repository** carry no assistant trailers. The session's `CLAUDE.md` for the public
  repository states this, since a project instruction takes precedence over the default attribution.
- **The private repository** keeps them, so `CONTRIBUTIONS.local.md` can be refreshed with step 1.
