---
name: orchestrate-agentdev
description: >-
  Use when the user wants to run one or more tasks in isolated agentdev
  containers and collect the results — e.g. "fan these subtasks out to separate
  agents", "run each of these in its own sandbox", "spin up N agentdev workers
  for this", or driving a batch of unattended `claude -p` jobs. Covers launching
  one or many agentdev sessions, passing each a task, and getting results back.
  Not for a single interactive agentdev session the user runs themselves.
---

# Orchestrating agentdev sessions

Spawn one or more **agentdev** containers, hand each a task, and collect results.
Each worker is an isolated, fresh agent; the controller (you) fans out and
gathers. This skill is the procedure and the safety rules — the working
implementation lives in `examples/one-shot-orchestrator/` in the agentdev repo.

## Before doing anything: confirm and plan

Launching workers **spawns containers and spends tokens**. Always:

1. Confirm the exact task list and the max concurrency with the user.
2. Show the command(s) you will run, and offer `--dry-run` first (it prints the
   resolved `podman` command and changes nothing).
3. Only launch real workers after an explicit go-ahead. Never auto-spawn a fleet.

## The primitive — one worker, one task

Everything is in a config file (there are no launch flags but `-c`, `--dry-run`,
and `--prompt`). The cleanest unattended worker writes the task to a file and runs
it with `--prompt`, which handles stdin and skip-permissions for you:

```bash
cat > worker.json <<'EOF'
{
  "workspace": { "source": "/path/to/repo", "mount": "repo" },
  "network": { "mode": "allowlist", "allow": ["api.anthropic.com"] }
}
EOF
echo "<the task>" > task.md
# ANTHROPIC_API_KEY comes from a .env/.envrc in the workspace (the agent loads it)
answer=$(agentdev -c worker.json --prompt task.md)
```

Three things are mandatory for an **unattended** worker (each fails or hangs if omitted):

- **`network.mode` in the config.** It has no default; a config without it is refused.
  Use `allowlist` with the model host (`api.anthropic.com`) and only the hosts the task
  needs (`orchestrate.sh` takes extra hosts from `ORCH_ALLOW`, space-separated). Use
  `off` only on the user's say-so. For anything beyond this minimal config (registries,
  SSH pushes, persistent homes), see the `write-agentdev-config` skill.
- **Credentials in a `.env`/`.envrc` in the workspace** (e.g. `ANTHROPIC_API_KEY=…`) —
  headless runs cannot do an interactive login, and agentdev passes no credentials
  through the config. An API key also keeps account-level claude.ai connectors out of
  the worker. If the key file must stay out of the repo, inject it with `workspace.files`.
- Use `--prompt <file>` (or a `one-shot` block) rather than a raw `-- claude -p "…"`:
  agentdev runs `claude --dangerously-skip-permissions` with stdin closed, so the worker
  neither stalls on approvals nor hangs on a TTY.

The worker is **ephemeral** — no `mounts.agent_folder`, so its home is discarded on exit.
`workspace.source` is the repo the task is about (default: the config file's dir).

agentdev prints its diagnostics to **stderr**, so stdout is clean — capturing
`$(…)` gives you just the agent's answer.

## Getting results back

- **Simple:** capture stdout, as above. Good for one text answer per task.
- **Structured / multiple artifacts:** bind a per-run channel dir via the config's
  `mounts.read_write` array (`[{ "src": "<host-dir>", "dest": "/external/<run>" }]`); the worker writes its
  result there with an **atomic rename** (temp → `mv`), and you read it after the
  worker exits. Completion needs no signal of its own: `agentdev` runs `podman
  run --rm` in the foreground, so the worker process exiting *is* "task done".
  `examples/one-shot-orchestrator/worker.sh` does exactly this.

## Fanning out (many workers)

- Prefer `examples/one-shot-orchestrator/orchestrate.sh <tasks-file>` — it already
  spawns one clean worker per task, throttles to `MAXJOBS`, waits on each child,
  and collects `out/result.txt`. Run its `./selftest.sh` to see the flow with no
  image or tokens.
- If issuing commands yourself: background each worker and `wait`, throttling to a
  sane concurrency (e.g. 4). Each **ephemeral** worker (no `mounts.agent_folder`) takes
  no lock, so they run concurrently and safely.
- **Never point multiple workers at one `mounts.agent_folder`** — the single-instance
  guard refuses the second. For a shared identity/skills, `cp -a` the agent home per
  worker, or provision each worker home with `sm sync --copy --agent-home
  <worker-home>/.claude` (see `docs/applying-sm-managed-skills.md`). Do provisioning
  **host-side, before launch** — a worker cannot usefully provision itself from inside
  its sandbox.

## Do not nest — spawn siblings from the host

Always run the workers from the **host** (or wherever the controller runs), as
sibling containers side by side. **Never** have a worker create another agentdev
container *inside itself* (running `podman`/`agentdev` within its own sandbox):

- It is not supported by default — the image runs unprivileged with no
  `/dev/fuse`, so nested rootless podman typically fails, and the launcher and
  agentdev image aren't present inside a worker anyway.
- Even when forced to work, the nested container's profile and workspace live
  inside the outer container's filesystem — ephemeral, lost on exit, and stacked
  on a second overlay.
- Recursion (agents nesting agents) has no central concurrency limit — a
  container fork-bomb.

If a worker needs more agentdev instances, it must **ask the host controller** to
spawn them — e.g. write a request into its channel's `in/`/`out/` dir and let the
host master launch the new siblings (which it can throttle and clean up). The
worker never launches containers itself.

## Procedure checklist

1. Gather the task list; agree on concurrency.
2. Ensure the workspace has a `.env`/`.envrc` with `ANTHROPIC_API_KEY` (exporting it on
   the host does nothing: agentdev passes no host environment), and that the image is
   present (`podman pull ghcr.io/gherlein/agentdev:latest`, or `make build` in the repo).
3. Dry-run one worker (`--dry-run`) and show it.
4. On go-ahead, launch — via `orchestrate.sh` for a batch, or the primitive for one.
5. Collect each result (captured stdout, or `<channel>/*/out/result.txt`).
6. Report per-task success/failure; a worker's non-zero exit or missing result
   file means it failed — surface its `stderr.log`/`agentdev.log`.

## References (in the agentdev repo)

- `examples/one-shot-orchestrator/` — the working controller + worker + selftest.
- `docs/user-guide.md` §5 — interactive vs one-shot.
- `docs/applying-sm-managed-skills.md` — giving workers a managed skill set.
- `docs/managing-context-and-memory.md` — auth modes and the three kinds of MCP.
