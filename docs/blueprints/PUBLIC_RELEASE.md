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
msg = re.sub(rb"(?m)^(Co-Authored-By: Claude[^\n]*|Claude-Session:[^\n]*|[^\n]*Generated with \[Claude Code\][^\n]*)\n?", b"", message)
return re.sub(rb"\n{3,}", b"\n\n", msg).rstrip() + b"\n"'
```

The message callback does not touch author and committer fields: some commits were authored by the assistant itself
(`Claude <noreply@anthropic.com>`), found by the pre-publication scan of 2026-12-04 (L-169). Rewrite identities with a
mailmap kept outside the mirror. Mapping the owner's own address to the GitHub noreply address is the owner's choice:

```bash
cat > ../public.mailmap <<'EOF'
Albert Hakobyan <OWNER_NOREPLY@users.noreply.github.com> Claude <noreply@anthropic.com>
# optional, the owner decides: hide the personal address
Albert Hakobyan <OWNER_NOREPLY@users.noreply.github.com> <OWNER_PERSONAL_EMAIL>
EOF
git filter-repo --force --mailmap ../public.mailmap
```

Redact the personal details the scan found in history (the tree copies are already redacted or listed in section 3):

```bash
cat > ../public.replace <<'EOF'
regex:tg:\d{8,10}==>tg:<owner-id>
MAC_LAN_ADDRESS==><lan-ip>
EOF
git filter-repo --force --replace-text ../public.replace --replace-message ../public.replace
```

Rehearsal of 2026-12-04 (L-171): a bytes literal cannot hold the emoji, so the callback matches the line by its text; a
`192.168.x.x` regex would also rewrite `192.168.0.0/16` in the egress deny list (`images/egress/squid.conf`) and its tests,
so the rule names the Mac's one address; the replace file also covers the owner's domain, the Mac's user and host name and
Windows profile paths, and must hold no `#` comment lines (filter-repo reads them as literal rules). On Windows, clone with
`--no-checkout -c core.longpaths=true` (the vendored font paths are too long) and remove `origin/HEAD` before rewriting.
The message check below also matches legitimate text ("Anthropic driver", `CLAUDE.md`, `claude/...` branch names); the
gate is that no trailer line (`Co-Authored-By: Claude`, `Claude-Session:`, `Generated with [Claude Code]`) remains.

Verify that nothing remains, in messages and in identities:

```bash
git log --format=%B | grep -Ei "claude|co-authored-by|anthropic" || echo clean
git log --format='%an %ae %cn %ce' | sort -u | grep -Ei "claude|anthropic" || echo clean
```

Both must print `clean`. Push only the branches meant to be public (`main` and its tags), never all local branches. Then
add the public remote and push.

## 3. Content to review in the public copy (the owner decides each item)

| Item | Where | Default for public |
|---|---|---|
| Private artifact links (`claude.ai/artifact/…`) | `docs/AGENT_STUDIO.md` header | remove; the files themselves are in `docs/mockups/` |
| Session links (`claude.ai/code/session_…`) | commit trailers only (stripped in step 2) | — |
| The design debate transcripts naming the models (Opus 5.5, Fable 5.1) | `docs/debate/` | keep as design history, or move to the local archive |
| Claude Code tooling (`CLAUDE.md`, `.claude/agents/`, `.claude/workflows/`, `docs/blueprints/`) | repository root | keep if the public repo should be buildable with Claude Code; otherwise move to the local archive |
| Personal context (the owner's Noetrix vault, coursework references, ARGUS links) | `docs/research/`, integration docs | review for anything private |
| Secrets | `.env` is gitignored; run `gitleaks detect` on the mirror anyway | must be empty |

## 3b. CI in the public copy

The private repository's CI runs on the owner's Mac (`runs-on: [self-hosted, dsa-mac]`). A public repository must never
target a self-hosted runner: a pull request from anyone could run code on the owner's machine. In the public copy the
`mac` job becomes a GitHub-hosted `ubuntu-latest` job (free for public repositories) with the same steps minus
`caffeinate`, and the `linux-pg` job runs on every push and pull request.

## 4. After the release

- **Future commits to the public repository** carry no assistant trailers. The session's `CLAUDE.md` for the public
  repository states this, since a project instruction takes precedence over the default attribution.
- **The private repository** keeps them, so `CONTRIBUTIONS.local.md` can be refreshed with step 1.
