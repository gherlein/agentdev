


# agentdev — Technical Design

> Companion to [`VISION.md`](./VISION.md) and [`README.md`](./README.md). This document
> specifies the implementation: the component breakdown, the one config file and its schema,
> the agent table, and the mount algorithm. It describes the code as it stands.
>
> **One config file defines the launch.** A run is **interactive** by default; adding a
> `one-shot` block makes agentdev run the named agent headless on a prompt and exit. The agent's
> on-disk state is just **host folders you mount** (`mounts.agent_folder`, with optional
> `mounts.history` / `mounts.memory` redirects). Credentials come from a `.env`/`.envrc` in the
> workspace, never the config. The CLI is `--dry-run`, `-c`, `--prompt`, and `-- command`.

**agentdev is self-contained.** It ships its own container image, entrypoint, and mount library,
and depends only on `podman` and `python3`. It adopts localdev's hardening (non-root user,
`--userns=keep-id`, external mounts, TLS/SSH passthrough) and implements all of it itself, while
inverting the one choice that matters: the agent's home is a folder you mount, never the host's
real `~/.claude`. Its defaults are the safe side: `network.mode` must be stated, SSH and USB are
off, the agent has no sudo or capabilities, protected host paths are never mounted, and git hooks
and config in a writable mount are read-only (VISION §5a).

---

## 1. Architecture overview

```
agentdev (this repo)
├── agentdev                  ← the launcher (bash); the only entry point
├── lib/
│   ├── config.sh             ← resolve + validate the one config file; settle every key
│   ├── jsoncfg.py            ← the strict schema + reader (get | list | rows | has | check | validate)
│   ├── agents.sh             ← the per-agent table (exec, home dirs, history/memory, model env, headless cmd)
│   ├── mounts.sh             ← build the podman mount plan (workspace, files, home, redirects, folders, tty,
│   │                           protected-path refusal, git lock)
│   ├── hostrun.py            ← snapshot host-run files before a run; report what changed after it
│   └── net.sh                ← network modes + the egress proxy and network sink sidecars
├── image/
│   ├── Containerfile         ← builds ghcr.io/gherlein/agentdev (hardened, non-root; claude/omp/pi + herdr)
│   ├── entrypoint.sh         ← UID/GID remap, host-home symlink, CA rebuild, gosu exec
│   ├── proxy.py              ← egress allowlist proxy, run as a sidecar from this image
│   └── sink.py               ← network sink: owns the agent's network namespace, refuses DNS, logs bypass attempts
├── templates/<agent>/        ← copy-by-hand starter kits (claude, omp, pi)
├── examples/                 ← worked config scenarios + the one-shot orchestrator
└── tests/                    ← offline smoke + matrix, live tiers, proxy unit tests
```

The launcher sources `config agents mounts net`. Shared state is a small set of globals the mount
plan and the podman assembly read. There are **no management subcommands**: the launcher only
launches (with `--dry-run` to preview).

### The image

Debian-slim, non-root `developer` user (UID 1000), no sudoers entry (the entrypoint adds one only
for a run with `"sudo": true`), and a `~/.ssh` directory (0700) for the `known_hosts` mount. It
carries the full localdev toolset plus the **Claude Code CLI**, **omp** (oh-my-pi), **pi**
(`@mariozechner/pi-coding-agent`), and the **[herdr](https://herdr.dev)** orchestrator. The
image is pulled from ghcr.io on first launch; pin the `image` key by digest (`make digest`) for a
reproducible run.

### The entrypoint

The launcher always starts it as container root (`--user 0`; under `--userns=keep-id` that is a
subordinate host UID, not host root). It removes the passwd entry podman injects for a host UID
other than 1000, `usermod`/`groupmod`s the `developer` user to `$HOST_UID`/`$HOST_GID`, renames its
login to `$HOST_USER`, points its home at `$HOST_HOME`, creates the **`$HOST_HOME →
/home/developer` symlink** (so an absolute `$HOME` resolves), writes `/etc/sudoers.d/agentdev` only
when `AGENTDEV_SUDO=1` (and removes it otherwise), optionally rebuilds the CA trust bundle, then
`exec gosu "$HOST_USER" "$@"`. A hardened run (the default) carries `--security-opt
no-new-privileges`, `--cap-drop all` and `--cap-add` for only `CHOWN DAC_OVERRIDE FOWNER SETUID
SETGID` (the launcher's `ENTRYPOINT_CAPS`); after `gosu` the user holds no capabilities, and
`no-new-privileges` keeps setuid binaries (`sudo`, `newuidmap`) from regaining any. A `"sudo": true`
run gets `-e AGENTDEV_SUDO=1` and podman's default capabilities instead. The symlink is why the launcher can
mount the agent home at `/home/developer/.claude` while the agent still sees it at `$HOME/.claude`.

---

## 2. The config file

The sole format is one JSON file, chosen by `-c` → `$AGENTDEV_CONFIG` → `./agentdev-config.json`.
It is validated **fail-closed** by `jsoncfg.py validate` before any key is read: an unknown or
misspelled key, a wrong type, or a value outside its enum aborts and names the key. Keys beginning
with `//` are comments. Relative paths resolve against the config file's directory.

### Schema (`lib/jsoncfg.py`)

| Group | Keys | Notes |
|---|---|---|
| (top) | `image` | container image |
| `workspace` | `source` `mount` `mode` `ssh` `usb` `files` | `mode` ∈ {rw, ro}; `files` is a list of `{source, name}` |
| `network` | `mode` `allow` `log` `mitm` | `mode` ∈ {off, none, allowlist}; **`mode` is required** (checked in `load_config` after validation) |
| `mounts` | `agent_folder` `read_only` `read_write` `history` `memory` `tty_devices` | `read_only`/`read_write` are lists of `{src, dest}`; `tty_devices` each `/dev/ttyX` |
| `one-shot` | `agent` `model` `prompt` | `agent` ∈ {claude, omp, pi}; **absence of the whole block ⇒ interactive** |
| (top) | `host_login` `sudo` | bools, default `false` |

Defaults that matter for safety: `workspace.ssh` and `workspace.usb` are `false`; `sudo` is
`false`; `network.mode` has none.

`jsoncfg.py` leaf types: `str`, `bool`, enum tuples, `str-list`, `tty-list`, `pair-list`
(`{src,dest}`), `file-list` (`{source,name}`). Verbs: `get` (scalar), `list` (string list),
`rows <key> <field…>` (fields of a list-of-objects, tab-separated), `has` (key present?), `check`
(parses?), `validate` (matches schema?). A `RETIRED` table turns old keys (`profile`, `auth`,
`template`, `sandbox`, `agent`, `model`, `mounts.devices`, `workspace.workdir`, …) into pointed
migration errors.

---

## 3. The agent table (`lib/agents.sh`)

`one-shot.agent` is a short name mapped to everything agent-specific. Container home base is
`/home/developer` (the host-home symlink target).

| agent | home items | history dest | memory dest | model env | headless |
|---|---|---|---|---|---|
| `claude` | `.claude` (dir), `.claude.json` (file) | `…/.claude/projects/<ENC>` | `…/projects/<ENC>/memory` | `ANTHROPIC_MODEL` | `claude --dangerously-skip-permissions -p "$(cat …)" </dev/null` |
| `omp` | `.omp` (dir) | — (sqlite DB) | `…/.omp/agent/memories` | — | `omp -p …` (best-effort) |
| `pi` | `.pi` (dir) | `…/.pi/agent/sessions` | — (no memory store) | — | `pi -p …` (best-effort) |

`ENC = "-" + <mount>` with `.` → `-` (the container workspace is the single segment `/<mount>`, so
Claude's `projects/` directory name is deterministic). A `history`/`memory` redirect whose agent has
no separable location (e.g. `pi` + memory) aborts with a clear message. Claude is fully wired; `omp`
and `pi`'s headless command and model env are best-effort (VISION §9).

---

## 4. Control flow of one launch

```
agentdev [--dry-run] [-c <config>] [--prompt <file>] [-- command...]
  │
  ├─ resolve config path (-c > $AGENTDEV_CONFIG > ./agentdev-config.json); load_config: validate + settle
  ├─ resolve workspace.source; DIR_NAME = workspace.mount or basename; ENC = -<DIR_NAME>
  ├─ RUN_MODE = one-shot if (one-shot block present OR --prompt) else interactive
  │     one-shot: validate agent; resolve + mount the prompt ro; COMMAND = bash -lc "<load .env/.envrc>; <headless cmd>"
  │     interactive: COMMAND = bash (or the trailing -- command)
  ├─ if mounts.agent_folder:  flock it + assert no live container (single-instance) + fixed --name/label
  ├─ collect_mounts: workspace; workspace.files (ro); agent home from agent_folder; history/memory redirects;
  │                  read_only/read_write {src,dest}; tty_devices
  │                  (every source checked against the protected host paths; git dirs under writable
  │                  mounts locked; writable roots collected for the host-run review)
  ├─ collect_ssh_mount (workspace.ssh: agent socket + known_hosts); model env (one-shot + agent model env); userns; workspace.usb
  ├─ setup_network (off | none [+ sink if log] | allowlist + proxy + sink; egress log into the agent home)
  ├─ privilege_args (--user 0; hardened: no-new-privileges + cap-drop all + ENTRYPOINT_CAPS; sudo: AGENTDEV_SUDO=1)
  ├─ assemble podman argv (net, userns, privileges, usb, devices, workspace, home, ssh, volumes, prompt, model, HOST_* env, -w /<mount>)
  │     --dry-run prints the settled plan + full podman command and EXITS here (no side effects)
  ├─ hostrun.py snapshot of the writable roots
  └─ podman run ... IMAGE  (bash by default, or the headless one-shot command)
     on exit (trap): teardown network; drop the temp mount-map file; hostrun.py report to stderr
```

An **ephemeral** run (no `agent_folder`) mounts no home, so the container's own `.claude` is created
and discarded with `--rm` — the clean room. A **persistent** run mounts `agent_folder`; `history`/
`memory` overlay host folders at the agent's known subpaths. Nothing is seeded: a fresh home starts
empty (agentdev pre-creates the empty, host-owned home dirs/files so podman has mount points).

---

## 5. The mount plan (`lib/mounts.sh`)

`collect_mounts DIR_NAME` builds four arrays — `WORKSPACE_MOUNT`, `HOME_MOUNTS`, `VOLUME_MOUNTS`,
`DEVICE_MOUNTS` — plus `MOUNTS_CONTENT` (the in-container `~/mounts` map), with one rule: every
container-side target is claimed once; a second claim on the same target is fatal (`register_target`).

- **workspace** — `WS_SOURCE:/<DIR_NAME>:<mode>`.
- **workspace.files** — each `{source, name}` is an existing host *file*, bound read-only at
  `/<DIR_NAME>/<name>` (the `.env` injection path).
- **agent home** — when `agent_folder` is set, each of the agent's home items is bound from
  `agent_folder/<item>` to `/home/developer/<item>` read-write, pre-created empty for a clean home.
- **history / memory** — the host folder is bound read-write at the agent's known destination
  (nested inside the `.claude` mount for Claude; that is a valid overlay). Unsupported for an agent
  without that separable folder → abort.
- **read_only / read_write** — `{src, dest}` pairs; `src` must be an existing directory, `dest` an
  absolute container path.
- **tty_devices** — each `/dev/ttyX`, verified to be a device node, passed with `--device`.
- **protected host paths** — `assert_not_protected` runs on every bind source above (and the prompt
  file): a source that equals, lies inside, or contains `~/.ssh`, `~/.claude`, `~/.claude.json` or
  `$CLAUDE_CONFIG_DIR` aborts, compared both literally (`realpath -ms`) and resolved
  (`realpath -m`). `/` is refused outright. `collect_ssh_mount` and `host_login` are the exempt,
  designed entries: one mounts only `~/.ssh/known_hosts`, the other a per-run copy.
- **git lock** — for the workspace (when `rw`) and each `read_write` pair, `_lock_git` finds every
  `.git` (`find -name .git -prune`). A directory gets its `hooks/`, `config` and (if present)
  `config.worktree` bound read-only at the same container path; so does each submodule git dir
  under `.git/modules` (any dir holding `HEAD`) and each `.git/worktrees/<name>/config.worktree`.
  A missing `hooks/` or `config` is created first on a real run, so the agent cannot create one. A
  `.git` *file* is reported on stderr and skipped. `GIT_LOCK_COUNT` feeds the plan's `git lock:`
  line. git rewrites config by renaming a lock file onto it, which a bind-mounted file refuses, so
  config writes fail inside.
- **config lock** — every writable mount (the `rw` workspace, each `read_write` pair, the
  agent-home dirs, `history`, `memory`) is recorded in `WRITABLE_PAIRS`. `_lock_config` runs
  after all mounts are collected. If the resolved config file is under one of them, it binds
  the file read-only at the matching container path, so the agent cannot edit, replace or
  delete it, and the next launch reads what the operator wrote. If the path as given
  (`JSON_CONFIG_GIVEN`, symlinks unresolved) is a symlink inside a writable mount, the launch
  is refused, because the agent could repoint it. `CONFIG_LOCK` feeds the plan's
  `config lock:` line.
- **host-run roots** — the workspace (when `rw`) and each `read_write` source go into
  `HOSTRUN_ROOTS`. `lib/hostrun.py` hashes every watched file (build, task, CI, editor, env and
  hook-manager files) and every executable there before the run, records every other file's exec
  bit, and after the run prints added / removed / modified / now-executable paths. `.git` is
  skipped (it is locked).

Source directories/files that are missing, not of the right type, or unreadable **abort the launch**
(fail-closed). `mkdir`/touch side effects are skipped under `--dry-run`.

---

## 6. Environment, credentials, and network

**Credentials never pass through the config.** The agent reads everything it needs
(`ANTHROPIC_API_KEY`, `AWS_*`, a gateway `ANTHROPIC_BASE_URL`, `CLAUDE_CODE_USE_BEDROCK`, …) from a
`.env` or `.envrc` in the workspace launch folder. An interactive shell loads it via the image's
`direnv` hook; a one-shot run's command sources it (direnv for `.envrc`, `set -a; . ./.env` for a bare
`.env`) before invoking the agent. A secret file that should stay out of the repo is injected via
`workspace.files`.

**Network** (`lib/net.sh`): `off` (host networking) · `none` (`--network none`; with `network.log`,
the agent joins a sink that has no network, so attempts are logged) · `allowlist` (a proxy sidecar from
the same image sits on an `--internal --disable-dns` podman network and a normal one; a **sink**
sidecar on the internal network owns the network namespace the agent joins with
`--network container:<sink>`. The sink, which alone holds `NET_ADMIN`/`NET_RAW`, routes every outside
address back to itself (`local default dev lo`), answers all DNS with NXDOMAIN, and logs every new
flow except the one to the proxy. `HTTP(S)_PROXY` points the agent at the proxy, whose address is in
the agent's mounted `/etc/hosts`, so a client ignoring the proxy is refused at once and logged.
Before the sink, podman's network DNS forwarded any name to the host's resolver; see
`docs/network-monitoring.md`). `network.log` writes `<agent_folder>/agentdev-egress.log`, shared by
the proxy and the sink (ephemeral if no `agent_folder`);
`network.mitm` adds per-URL filtering with a per-run CA. Because model routing lives in `.env`,
agentdev does not derive the model endpoint — under `allowlist` you add the model host to
`network.allow`. The sidecars and networks are removed by the EXIT trap. Allowlist names must be fully
qualified: the sidecar's bridge-network DNS search list is `dns.podman`, not the host's `search`
domain, so LAN short names (`dgx1`) do not resolve. This is deliberate. Inheriting the host search
domain would silently widen what a short allowlist entry can reach.

---

## 7. Single-instance guard (persistent home)

A mounted `agent_folder` is a shared folder a run mutates live, so at most one run may hold it at a
time. The guard is layered: a `flock` on `<agent_folder>/.agentdev.lock-file` (serializes launchers;
the fd is closed in the podman child so a detached container cannot pin it), a live-container
assertion (`podman ps --filter label=agentdev.home=<path>`, catching an orphan whose launcher died),
and a fixed `--name` per folder (the runtime itself refuses a second `run`). Ephemeral runs need no
guard — each gets its own throwaway home.

---

## 8. Scope boundary

**In:** the self-contained image; the single strict fail-closed config file; the minimal CLI
(`--dry-run`, `-c`, `--prompt`, `-- command`); interactive and one-shot runs; the agent name→executable
map (claude fully wired, omp/pi present); mounted-home state with optional history/memory redirects;
`.env`/`.envrc` credentials; `workspace.files` injection; `read_only`/`read_write`/`tty_devices`
mounts; network `off`/`none`/`allowlist` with egress logging and an optional MITM tier; the
single-instance guard for a shared home.

**Deliberately out of scope** (cut, not deferred — ordinary files, `.env`, mounts, git, and a shell
cover them): profile/modes machinery, template auto-seeding, workspace copy-on-write / patch-review,
overlay/immutable templates, fleet / best-of-N, cost accounting, and any management subcommand.

**Next:** deepen `omp` and `pi` (their headless command, model env, and redirect targets) so one-shot
is as solid for them as for Claude.

---

*North star: the agent's entire self — what it was told, everything it remembers, and everything it
did — is just folders you mount and control, and one config file defines exactly how it runs.*
