# DESIGN-agents: codex, and every agent fully wired

Date: 2026-11-05. Status: proposed.

## Why

agentdev-lab's factory is moving to pi as its default agent, with codex and Claude Code as
the first alternates and omp as the backup. Today only Claude is fully wired (`lib/agents.sh`):
pi and omp are "best-effort", codex is absent, `one-shot.model` reaches Claude only, and skills
mount only at `~/.claude/skills`. A factory role must be able to name any of the four agents,
its model, its skills and its history/memory location, and have agentdev honor each one or
refuse the config.

## Goals

1. **codex is a supported agent**: in the image, in the agent table, headless one-shot, its
   login staged per run like Claude's.
2. **`one-shot.model` works for every agent**, passed the way that agent takes a model.
3. **Skills reach every agent** at the path that agent reads.
4. **History and memory redirects** are defined for every agent that has a separable store; a
   config asking for one an agent lacks is refused (as today).
5. **pi, omp and codex leave "best-effort"**: each has a live one-shot test, like Claude's.

## Non-goals

- Automatic fallback from one agent to another at run time. A config names one agent.
- Model routing inside an agent's own config files (pi's `models.json`, omp's `models.yml`,
  codex's `config.toml`). Those stay in the agent home the operator seeds. `one-shot.model`
  only selects among what that home declares.
- MCP for agents other than Claude (unchanged: `mcp` stays Claude-only, refused otherwise).

## Anti-goals

- A config that silently ignores a key for the chosen agent. Every key either takes effect or
  aborts the launch, naming the key and the agent.

## Design

### Agent table (`lib/agents.sh`)

| | claude | pi | omp | codex |
|---|---|---|---|---|
| home items | `.claude/`, `.claude.json` | `.pi/` | `.omp/` | `.codex/`, `.agents/` |
| headless | `claude --dangerously-skip-permissions -p "$(cat P)"` | `pi -p "$(cat P)"` | `omp -p "$(cat P)"` | `codex exec --skip-git-repo-check --sandbox danger-full-access - < P` |
| model | env `ANTHROPIC_MODEL` | `--model M` | `--model M` | `-m M` |
| skills dest | `~/.claude/skills` | `~/.pi/agent/skills` | to verify (see Open) | `~/.agents/skills` |
| history dest | `~/.claude/projects/ENC` | `~/.pi/agent/sessions` | none (sqlite) | `~/.codex/sessions` |
| memory dest | `~/.claude/projects/ENC/memory` | none | `~/.omp/agent/memories` | `~/.codex/memories` (seen on the host; confirm by live test) |
| host login file | `~/.claude/.credentials.json` | `~/.pi/agent/auth.json` (OAuth subscriptions and stored keys; pi refreshes it in place) | none | `~/.codex/auth.json` |

`--sandbox danger-full-access` because the container is the sandbox: codex's own sandbox
(Landlock/seccomp) is not expected to work inside rootless podman, and its default read-only
sandbox would make every coding step fail. All stdin is closed or redirected, as today, so no
headless run waits on a TTY.

### Model

`one-shot.model` is validated as a model name (`[A-Za-z0-9._:/@-]+`) and passed per the table.
For pi and omp it is a pattern matched against the models the agent's home declares; an
unknown model is the agent's error, surfaced through the step's exit status.

### Skills

The skills bundle is staged once per run (unchanged) and mounted read-only at the chosen
agent's skills dest. Hand-placed skills in a persistent home are folded in from that same dest.

### Login (`host_login`)

`host_login: true` stages the host login of the configured agent: a per-run copy, mounted
read-write at the agent's login path, discarded on exit (today's Claude mechanism, now keyed by
agent). For codex the source is `$CODEX_HOME/auth.json`, else `~/.codex/auth.json`; for pi,
`$PI_CODING_AGENT_DIR/auth.json`, else `~/.pi/agent/auth.json`. A missing or empty (`{}`) login
file aborts the launch. omp, with no host login file, refuses `host_login: true`.

pi and codex both refresh OAuth tokens by rewriting the file. A per-run copy discards the
refresh; whether that strands the host's copy is Open item 3, for both agents.

### Image

Install `@openai/codex` with npm at a pinned version, beside pi. `make build` then `make digest`.

### Tests

- Offline (matrix): each agent's headless command, model flag, skills dest, history/memory
  dest, and every refusal (memory for pi, history for omp, host_login for pi/omp, mcp for
  non-Claude).
- `test-live-agent`: a one-shot per agent that writes a file in the workspace and prints a
  marker, with the network allowlist set to that agent's endpoint; the egress log must show
  only allowed hosts. codex runs with host_login; pi and omp against the lab's SGLang.

## Open (verify before or during the build, not guessed)

1. **omp's skills dir.** omp is a pi fork; `~/.omp/agent/skills` is likely but unconfirmed.
   Until verified, `skills` with `agent: omp` is refused.
2. **codex hosts** for the allowlist (expected `api.openai.com`, `auth.openai.com`,
   `chatgpt.com`): taken from the egress log of the first live run.
3. **codex and pi login refresh.** OpenAI's docs say a ChatGPT login refreshes `auth.json` in
   place and the refreshed file should be kept; pi does the same for its OAuth logins. A per-run
   copy discards the refresh. If the refresh rotates the token and invalidates the host's copy,
   `host_login` for these agents must write the refreshed file back (or the operator uses an API
   key). Settled by a live test that runs past a refresh. Neither login exists on the dev host
   yet (pi's `auth.json` is `{}`, codex has none).
4. **codex `-m` under `exec`.** The non-interactive docs don't list it; the CLI does. Confirmed
   by the live test.
