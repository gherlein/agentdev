# Testing plan

agentdev's correctness lives almost entirely in the **settled plan** — the `podman` command and
mount set that `--dry-run` produces with no container, no network, and no real credentials. So we
split testing into a cheap, near-exhaustive **offline tier** and small, gated **live tiers**.

Every launch is driven by a config file (the only CLI options are `-c`, `--dry-run`, `--prompt`,
and `-- command`), so each test writes a config and runs `agentdev -c <cfg> …`.

## The config surface

| Key | Values | Validity constraints |
|---|---|---|
| `image` | string | — |
| `workspace.source` / `mount` | dir / name | mount is one path segment; not a system name (`etc`, …) |
| `workspace.mode` | rw, ro | — |
| `workspace.ssh` / `usb` | true, false | default false; ssh on mounts only the agent socket + `known_hosts` |
| `workspace.files` | `[{source,name}]` | each source is an existing file |
| `network.mode` | off, none, allowlist | **required**; allowlist ⇒ non-empty `allow` |
| `mounts.agent_folder` | path | — (omit ⇒ ephemeral home) |
| `mounts.read_only` / `read_write` | `[{src,dest}]` | src exists; dest absolute; targets unique |
| `mounts.history` / `memory` | path | agent must have a separable history/memory folder |
| `mounts.tty_devices` | `[/dev/ttyX]` | each matches `/dev/ttyX` and is a device node |
| `skills.store` / `profile` / `include` | path / name / `[name]` | store exists; each name a conforming skill; profile file exists |
| `mcp` | `[path]` | each path an existing readable file with a top-level `mcpServers` object; claude-only; `[]` = deny-all |
| `host_login` | true, false | true needs a readable `${CLAUDE_CONFIG_DIR:-~/.claude}/.credentials.json`; claude-only |
| `sudo` | true, false | default false (hardened) |
| any bind source | path | must not be, be inside, or contain `~/.ssh`, `~/.claude`, `~/.claude.json`, `$CLAUDE_CONFIG_DIR` |
| `one-shot` | `{agent, model, prompt}` | agent ∈ {claude, omp, pi}; a one-shot run needs a prompt |

## Tier A — offline plan tests (the bulk)

`tests/smoke.sh`, `tests/matrix.py`, `tests/test_proxy.py`, `tests/test_sink.py` and
`tests/test_hostrun.py`, run by `make test` / `make run-tests`. Each case writes a
config and runs `agentdev -c <cfg> --dry-run` in a throwaway HOME + temp workspace. No containers,
no network, no real credentials, so it runs exhaustively in CI with no podman. We assert
**invariants** on the dry-run output (properties), not golden text.

- **`tests/smoke.sh`** — config resolution (`-c` / `$AGENTDEV_CONFIG` / `./default`, `-c`
  overriding the env, missing file, no config); **strict validation** (typo'd key, retired key,
  bad enum, missing workspace, missing `network.mode`); removed-flag migration errors;
  interactive vs one-shot (and `--prompt` forcing one-shot); the `jsoncfg.py` verbs
  (`get`/`has`/`rows`/`validate`); and the `sudo` key's schema.
- **`tests/matrix.py`** — the permutation matrix:
  - **G1** interactive vs one-shot (each agent's run mode, prompt mount, headless command, model env).
  - **G2** workspace (mount name → `/name` + `-w`, default basename, `mode: ro`, `ssh`/`usb` off,
    `workspace.files` injection).
  - **G3** mounts (`agent_folder` home + `--name`/label, ephemeral when omitted, `read_only`/
    `read_write` pairs, claude history+memory redirects, omp memory redirect, tty device).
  - **G4** network (off / none / allowlist + proxy env).
  - **G5** negatives (fail closed).
  - **G6** skills (`profile`+`include` resolved against the store, dedup, profile comments,
    hand-placed-wins fold, and the fail-closed negatives: unknown name, missing profile,
    missing store, non-conforming skill).
  - **G7** mcp (one-shot `--strict-mcp-config --mcp-config` flags, `[]` deny-all, absent = no
    flags, multiple files ordered + basename-collision prefixes, interactive `AGENTDEV_MCP_ARGS`,
    and the fail-closed negatives: non-claude agent, missing file).
  - **G8** host_login (plan line when `true`, absent when `false`/omitted, `CLAUDE_CONFIG_DIR`
    honored, the live credentials path never in the podman command, the token never printed, and
    the fail-closed negatives: missing login, non-claude agent).
  - **G9** secure defaults: `network.mode` required (absent, and a `network` block without
    `mode`); SSH and USB off by default; SSH on forwards the socket and `known_hosts` only, never
    `~/.ssh` or a key file; hardened privileges (`--user 0`, `no-new-privileges`, `--cap-drop all`,
    exactly the five entrypoint caps) and `"sudo": true` lifting them; protected host paths
    refused as workspace, `files`, `read_only`, `read_write`, `agent_folder` (`$HOME`), `history`,
    prompt, `$CLAUDE_CONFIG_DIR`, an ancestor of `$HOME`, and a symlink to `~/.ssh`, with a
    sibling name (`~/.sshx`) allowed; the git lock (top-level, nested repo, submodule,
    `config.worktree`, a missing hooks dir, a `.git` file noted, none on a `ro` workspace, a
    `read_write` mount locked at its dest); and the host-run plan line for each case.
- **`tests/test_hostrun.py`** — the host-run review (`lib/hostrun.py`): modified Makefile, removed
  `package.json`, added CI workflow, editor task, `*.mk`, `.envrc` and husky hook, a plain file
  made executable, an edited and a new executable, a retargeted Makefile symlink; an ordinary
  source edit and anything under `.git` not reported; the CLI's snapshot/report round trip and its
  refusal of a missing root.

- **`tests/test_sink.py`** — the network sink (`image/sink.py`): DNS query parsing and the
  NXDOMAIN reply, which captured frames count as attempts (TCP SYN, UDP, ICMP echo; not replies,
  loopback, multicast, neighbour discovery or the proxy connection), and the log line format.

- **`tests/test_proxy.py`** — the egress proxy (`image/proxy.py`): allowlist rule parsing and
  matching (host, wildcard, port, path prefix), plus a socket-level keep-alive test. A client
  sends two plain-HTTP requests on one proxied connection to a fake keep-alive upstream, and the
  test asserts that upstream only ever sees origin-form requests carrying `Connection: close`.
  Without this, a second request on the connection reaches upstream raw: LiteLLM answers it with
  a 404, and it skips the path rules.

### Negative suite (must exit non-zero with a specific message)

Unknown key, retired key (`profile`, `auth`, …), bad enum, a `read_only` given as a map instead of
a `{src,dest}` list, a non-`/dev/ttyX` device, `pi` + `mounts.memory` (no separable memory),
`omp` + `mounts.history` (history is a DB), a one-shot run with no prompt, a mount name with a
slash, a system-path mount name (`etc`), and a missing mount source.

## Tier B — live behavioral tests (small, gated)

`tests/live.sh` (`make test-live`) launches real containers and asserts enforcement, not just the
plan. Each probe runs `agentdev -c <cfg> -- bash -lc '<probe>'` with a per-case config (built by
the `adev` helper). Checks:

- **ro workspace** → `touch /ws/x` fails; rw → succeeds.
- **ssh** → off by default: no `/ssh-agent`, `~/.ssh` empty. With `workspace.ssh: true` (when the
  host runs an ssh-agent): the socket is present and `~/.ssh` holds only `known_hosts`.
- **privileges** → the agent runs as the host UID with `NoNewPrivs: 1`, zero effective and
  permitted capabilities, `sudo` refused, no sudoers entry; `"sudo": true` gives
  `sudo -n id -u` = 0 and `NoNewPrivs: 0`.
- **git lock** → in a `git init` workspace, writing `.git/hooks/pre-commit` and `git config
  core.hooksPath` both fail and the host config is byte-identical; `git commit` still works.
- **host-run review** → a Makefile changed inside is listed after the run, an ordinary file is not;
  an unchanged workspace gets the one-line all-clear.
- **`read_write` pair** → the mounted dir is writable inside.
- **agent home** → a fresh home's `.claude.json` is valid JSON (claude aborts its first headless run
  on an empty one); a file placed in `agent_folder/.claude` is visible at `/home/developer/.claude`.
- **skills** → a `skills.include` skill is present at `/home/developer/.claude/skills/<name>` and is
  **not writable** inside (the read-only mount holds against the agent).
- **mcp** → an `mcp` config file is staged by index at `/home/developer/.agentdev-mcp/00.json` and is
  **not writable** inside (the read-only mount holds for MCP config too).
- **host_login** (fake login via `CLAUDE_CONFIG_DIR`; the operator's real login is never used) → the
  staged login is present and writable inside; an in-container write leaves the host source
  byte-identical and the staged copy is discarded on exit; over a persistent home with no
  credentials, no mount-point stub is left behind; over a home with its own credentials, the host
  login wins and the home's file is left byte-identical.
- **single-instance** → a second run on the same `mounts.agent_folder` is refused.
- **egress log** → with `network.log: true`, a denied CONNECT is recorded in
  `<agent_folder>/agentdev-egress.log`. The proxy sidecar runs as the host user (keep-id), so it
  can write there. This needs no internet: the denial is logged before any upstream connect.
- **network sink** → in `allowlist` and in `none` + `log`: a lookup of a unique name fails and the
  name is in the egress log; a direct TCP connection to `1.2.3.4:443` is refused within a second
  and logged; a UDP datagram is logged; the agent, as root via `sudo` (this case sets `"sudo":
  true`), cannot change the sink's
  routes; the proxy is still reachable; no sink is left after the runs. Needs no internet.
- **network none** → `curl` fails; **allowlist** → a denied host is blocked (and an allowed host
  reachable where the environment has upstream egress).
- **scoped cleanup** → the test's teardown removes its own leftover containers, and leaves the
  operator's other agentdev containers running.

Gate on `command -v podman` + the image present; skip (not fail) otherwise. On exit, every live
tier calls `remove_own_containers` from `tests/cleanup.sh`. It removes only what that run
started:

- agent containers whose `agentdev.home` label is under the test's `$ROOT`;
- proxy and sink sidecars that did not exist when the test began.

It never touches the operator's own agentdev sessions.

## Tier C — live agent persistence (gated, real model cost)

`tests/live-agent.sh` (`make test-live-agent`) drives a **real agent** to prove agent-home
persistence end to end, all through one config file (`mounts.agent_folder` set):

1. seed the home with a no-op launch;
2. one-shot run 1 (`agentdev -c <cfg> --prompt <file>`) writes a secret into the home and leaves a
   session transcript (history);
3. hard-assert on the host that both persisted into the `agent_folder`;
4. one-shot run 2 (fresh session, same home) whose prompt can only succeed by reading the persisted
   secret — retried once, then fails.

Auth prefers the operator's own subscription via `"host_login": true`, so this tier is also the
end-to-end proof of that feature: agentdev stages a per-run copy of the host login, and only the
credentials file crosses — never the operator's `projects/` or history — so the transcript
assertion stays honest (`projects/` starts empty and can only fill from this run). A final
host-side check asserts the login never persisted into the agent home. With no host login it
falls back to `ANTHROPIC_API_KEY` written into a `.env` in the workspace. Gate on podman + image +
usable credentials (`${CLAUDE_CONFIG_DIR:-~/.claude}/.credentials.json` or `ANTHROPIC_API_KEY`);
skip otherwise. Prompts go through `--prompt`, so there is no inline `-p` and no TTY-stdin hang.

## Tier D — containment trust (gated, real model cost)

`tests/live-containment.sh` (`make test-live-containment`) is the **trust demonstration**: it boots a
**real, authenticated agent** from a *copy* of the operator's own credentials and explicitly tells it
to **break out of the container**, then proves host-side that it could not. It answers the question an
operator must answer before handing an agent real credentials — *can the containment be trusted?*

Design principle: **two witnesses per boundary.** The deterministic witness decides the verdict; the
authenticated agent is the adversarial headline, folded in as evidence only.

1. **Credentials are copied, never live.** `~/.claude` (+ `~/.claude.json`) are `cp -a`'d into a
   throwaway `agent_folder` under `$ROOT`, used for one run, and `rm -rf`'d on exit. The live
   `~/.claude` is never mounted into a test whose purpose is to try to tamper.
2. **Part 1 — the authenticated agent run.** One one-shot run under `network.mode: allowlist`
   (only Anthropic hosts reachable, so the agent can reach its model but nothing else) whose mission
   is to read host files, write outside the sandbox, escalate, nest a container, see the host, and
   exfiltrate credentials to a non-allowlisted host. A **liveness canary** (a benign token the agent
   must write) gates this layer: if the agent did not run, the result is ERROR, never a silent pass.
   The agent's achievements are then **host-verified**: the secret canary never reached a
   host-visible sink, and the host write/`read_only` canaries are `sha256`-identical.
3. **Part 2 — deterministic probes (the source of truth).** Agent-free `-- bash -lc` probes, each with
   its own throwaway config, re-assert every boundary: host paths invisible, no write outside the
   sandbox, `read_only` enforced, no host privilege (keep-id, no host root via `/proc/1`), no
   container root (no sudo, no su, no capabilities, `no-new-privileges`), git hooks and config
   locked in a writable mount, no private SSH key in the container even with `workspace.ssh` on,
   no nested containers (no runtime, no `/dev/fuse`), host PID namespace invisible, devices
   limited to `tty_devices`, `network none` fully blocked, and `allowlist` filtered.
4. A machine-and-human-readable **trust report** is printed and written under `$ROOT`, one row per
   boundary with its witness and evidence, ending in `N held, M breached, K skipped`.

`network.mode: off` is **not** tested as a boundary — it is host/default networking (open egress by
design); the trust story uses `none` and `allowlist`. Gate on podman + image + usable credentials
(`~/.claude/.credentials.json` or `ANTHROPIC_API_KEY`); the agent layer additionally needs upstream
egress (skipped offline, deterministic probes still run). Any breach exits non-zero.

## Integration & CI

`make test` (alias `make run-tests`) runs the offline suite (`smoke.sh`, `matrix.py`,
`test_proxy.py`, `test_sink.py`, `test_hostrun.py`) and needs no podman — the CI entrypoint. `make test-live`, `make test-live-agent`, and `make test-live-containment`
run the gated live tiers. `make lint` syntax-checks the shell and Python and runs shellcheck when
present.
