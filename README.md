<p align="center"><img src="images/botbrig-logo.jpg" alt="botbrig logo" width="256"></p>

# botbrig

Run a coding agent in an isolated container where **one JSON config file defines the entire
launch**. By default a run is **interactive** — botbrig drops you into a shell and *you* run
the agent (`claude`, `omp`, `pi` supported out of the box). Add a **`one-shot`** block to the config and botbrig runs the
agent itself, headless, on a prompt, then exits.

> **botbrig was called agentdev until December 2026.** The old name was already taken on
> GitHub, so it was renamed. A brig is a ship's jail: the bot is held there for a run and let
> out when it ends. Nothing about how it works changed, only the names: the command is
> `botbrig`, the config is `botbrig-config.json` (`$BOTBRIG_CONFIG`), agent homes default to
> `~/.botbrig/`, and the image is `ghcr.io/gherlein/botbrig`. To move an existing setup, rename
> your config files, `mv ~/.agentdev ~/.botbrig` and `~/.config/agentdev ~/.config/botbrig`,
> and update any `~/.agentdev` paths inside your configs. botbrig stops with a message naming
> the fix if it finds an old `agentdev-config.json` or `$AGENTDEV_CONFIG`.

The agent's **home** is just host folders you mount in (`mounts.agent_folder` and
`mounts.read_write`) — never your real `~/.claude` unless you point it there. For a **clean
room**, mount **empty** folders so history starts fresh; to **persist** what the agent learned
and did across runs, add its **memory** folder and its **project (transcript)** folders to
`mounts.read_write`. They're plain directories you own — `cp`, `rm`, `tar`, `git` them — and
botbrig never versions them or hides them behind management subcommands. We ship example
configs for the common setups.

> **Claude Code is the primary agent; `omp` (oh-my-pi) and `pi` also ship.** botbrig is
> agent-agnostic by design — the home is just "the home dir(s) for *this* agent." See
> [`VISION.md`](./VISION.md) and [`DESIGN.md`](./DESIGN.md).

botbrig is **self-contained**: it ships its own container image, entrypoint, and mount
library, and depends on nothing but `podman` and `python3`.

## How an agent home works

An agent looks for its config in fixed places in its home: `~/.claude`, `~/.pi`, `~/.omp`. To
give it a different config, botbrig does not change the agent; it changes what is *at* those
places inside the container. You can keep as many configs (profiles) on the host as you like,
and each run sees one of them as if it were your normal setup.

```mermaid
flowchart LR
  subgraph host[Host]
    P1[profiles/review/<br/>.claude/ + .claude.json]
    P2[profiles/local-coder/<br/>.omp/agent/models.yml ...]
  end
  subgraph c1[Container A]
    H1[/home/developer/.claude<br/>/home/developer/.claude.json/]
  end
  subgraph c2[Container B]
    H2[/home/developer/.omp/]
  end
  P1 -->|bind mount, rw| H1
  P2 -->|bind mount, rw| H2
```

What makes that work:

1. **A profile folder on the host, laid out like a home.** `mounts.agent_folder` is a folder
   holding the agent's dotfiles exactly as they would sit in `~`. Keep one per profile.
2. **A list of what each agent keeps in its home.** botbrig has one small table
   (`lib/agents.sh`): claude keeps `.claude/` and `.claude.json`; pi keeps `.pi/`; omp keeps
   `.omp/`.
3. **Bind mounts onto the container's home.** Each of those items is mounted read-write from the
   profile folder at the same spot under the container user's home, `/home/developer`. The agent
   starts, looks in `~/.claude`, and finds that profile's files. Whatever it saves (settings,
   sessions, memory) lands back in the host folder, so the profile persists between runs.
4. **The same user on both sides.** The container runs with `--userns=keep-id`, so the container
   user *is* your host user: files the agent writes stay owned by you, and it can read what you
   put there (see [Why podman](#why-podman-and-why-rootless)).
5. **Absolute paths still resolve.** Configs often hold absolute host paths (a hook at
   `/home/you/.claude/hooks/x.sh`, a plugin's install path). The entrypoint symlinks your host
   home path to `/home/developer`, so those paths land on the mounted profile.
6. **A few fix-ups an agent would otherwise trip over:**
   - **Missing pieces are created.** A new profile folder gets empty dirs, and claude's
     `.claude.json` is seeded as `{}`, because claude aborts a headless run on an empty file.
   - **Secrets never live in the profile.** The Claude login is a per-run copy of your host login
     ([`host_login`](#host_login--reuse-your-host-claude-login)), deleted at exit; API keys and
     model routing come from a `.env`/`.envrc` in the workspace.
   - **Optional overlays.** `mounts.history` and `mounts.memory` mount the session-history or
     memory subfolder from a separate host folder on top of the home.

In short: the folders hold the files, a small table says where each agent expects them, and bind
mounts put them there, with the same user ID and a home-path symlink so everything inside looks
exactly like your normal setup.

**Keep a profile in one folder.** Every relative path in a config resolves from the config file's
folder, so a profile can carry its own home next to its config and be copied anywhere:

```text
review/
├── botbrig-config.json     "workspace": { "source": "~/src/my-project" }, "mounts": { "agent_folder": "./home" }
└── home/
    └── .claude/CLAUDE.md, settings.json, skills/ ...
```

`botbrig -c review/botbrig-config.json` runs it. A profile's own content is a few KB, so keeping
one folder per profile duplicates almost nothing; share skills with the `skills` key or `sm` in
copy mode (a symlink to a store outside the home does not resolve inside the container). See
[`examples/isolated`](./examples/isolated) and [`examples/persistent`](./examples/persistent).

## Prerequisites

- **Linux** with **rootless [podman](https://podman.io)** — the reason it must be podman is below.
- **python3** — the launcher parses the JSON config with it (already a Claude Code prerequisite).
- **The container image** — pulled from ghcr.io on first launch, or built locally with `make build`.
- **Credentials** — either your existing host claude login, reused per run with
  [`"host_login": true`](#host_login--reuse-your-host-claude-login), or `ANTHROPIC_API_KEY` (and
  any model routing) from a `.env`/`.envrc` in the workspace.

### Why podman (and why rootless)

botbrig's core promise is that the agent's home and your workspace are **plain folders you
own** — seed, `cp`, `git`, or `rm` them with no special tooling. That only holds if the files
the agent writes come out owned by *you*, not `root`. Rootless podman is what delivers it:

- **No root daemon.** Containers run as your user; nothing privileged runs on the host.
- **`--userns=keep-id` maps the container user to your host UID**, so every file written into
  the mounted home and the workspace is host-owned. This is the linchpin of the whole
  plain-folder model and of the clean-room ownership guarantees.

A rootful Docker daemon runs as root and writes **root-owned** files into those folders, which
breaks that model — so podman rootless is a hard requirement today. (Rootless Docker preserves
the same ownership model and could be supported later; rootful Docker can't be, without
`--user` entrypoint surgery.)

## Install

See [Prerequisites](#prerequisites) for requirements (Linux + rootless podman).

### Install from Homebrew

```bash
brew tap gherlein/tap
brew trust gherlein/tap          # a tap must be trusted before its formulae load
brew install botbrig
```

Homebrew installs the launcher and `podman`; the container image is pulled from ghcr.io on
first launch. Upgrade/remove with `brew upgrade botbrig` / `brew uninstall botbrig`.

### Install from the repo

```bash
git clone https://github.com/gherlein/botbrig ~/src/botbrig && cd ~/src/botbrig
make build                       # build the container image once
make install                     # symlink the launcher into ~/.local/bin
```

`make install` **symlinks** the launcher (it sources `lib/`, `templates/`, and `image/` from
the checkout), so edits and `git pull` take effect immediately. `make` with no target lists
every target; `make uninstall` removes the symlink.

## Run it

```bash
cd ~/src/my-project
cp -r ~/src/botbrig/templates/claude ./botbrig && cp botbrig/botbrig-config.json .
<edit config>
botbrig --dry-run          # print the settled plan 
botbrig                    # no one-shot block -> a shell; run `claude` inside
```

The templates reach only the model API (`network.mode: "allowlist"` with `api.anthropic.com`).
Add the hosts a task needs to `network.allow`, or set `"off"` deliberately for full internet;
there is no default. See [Secure defaults](#secure-defaults) for what else is off until you turn
it on.

The command line is tiny — the config file carries everything:

| Flag | Effect |
|---|---|
| `-c`, `--config <path>` | optionally select the config file (else `$BOTBRIG_CONFIG`, else `./botbrig-config.json`) |
| `--dry-run` | print the settled plan and the `podman` command, then exit — launch nothing |
| `--prompt <file>` | run one-shot on this prompt file (sets/overrides `one-shot.prompt`) |

(Append `-- COMMAND` to run a command instead of the interactive shell.)

## Configuration

One JSON file is the whole truth. It's validated **fail-closed** — an unknown key, wrong
type, or bad value aborts before the container starts and names the offender. Relative paths
resolve against the **config file's directory**. Keys beginning with `//` are comments.

A config declares the shared container setup. By default that's an **interactive** run — you
get a shell and run the agent yourself. Add a `one-shot` block to make botbrig run the agent
itself, headless, then exit. Here's a whole file; each block is explained below it.

```jsonc
{
  "image": "ghcr.io/gherlein/botbrig:latest",   // container image (pin by digest for reproducibility)

  "workspace": {
    "source": ".",                 // host folder to mount
    "mount":  "work",              // its name in the container -> /work   (default: basename of source)
    "mode":   "rw",                // rw | ro
    "ssh":    false,               // true: forward the ssh-agent socket + ~/.ssh/known_hosts (ro); never key files
    "usb":    false,               // true: pass /dev/bus/usb
    "files": [                     // host files dropped INTO the working folder, read-only, by a chosen name
      { "source": "~/vault/prod.env", "name": ".env" }
    ]
  },

  "network": { "mode": "allowlist", "allow": ["api.anthropic.com"], "log": false, "mitm": false },  // mode REQUIRED: off | none | allowlist

  "sudo": false,                                                          // true: passwordless sudo inside (default: hardened, no sudo)

  "mounts": {
    "agent_folder": "~/.botbrig/homes/myproject",                        // host dir mounted as the agent's home (omit = ephemeral)
    "read_only":  [ { "src": "~/ref/standards", "dest": "/standards" } ], // folder pairs, bind-mounted read-only
    "read_write": [ { "src": "~/out/shared",    "dest": "/shared" } ],    // folder pairs, bind-mounted read-write
    "history": "~/.botbrig/myproj/history",                              // optional: send THIS session's history to a separate host folder (botbrig knows where it lands in the home)
    "memory":  "~/.botbrig/myproj/memory",                              // optional: send THIS session's memory to a separate host folder
    "tty_devices": ["/dev/ttyUSB0"]                                       // serial/tty devices to pass through (/dev/ttyX)
  },

  "skills": {                                                             // a read-only bundle from the shared store (omit for none)
    "store":   "~/.local/share/skills",                                  // the shared, flat skills store (default: XDG data home)
    "profile": "backend",                                                // a named bundle: $XDG_CONFIG_HOME/botbrig/profiles/backend
    "include": ["git-ops", "documentation"]                              // extra skills by name (composes with the profile)
  },

  "mcp": ["~/.config/botbrig/mcp/codebase-memory.json"],                 // a strict allowlist of MCP config files (omit to inherit the home; [] = no servers)

  "host_login": true,                                                     // stage a per-run copy of your host claude login (claude only; default false)

  // Omit "one-shot" for an interactive shell; include it to run the agent headless, then exit:
  "one-shot": {
    "agent":  "claude",                              // supported agent: claude | pi | omp (botbrig maps it to the in-container executable)
    "model":  "claude-opus-5-5",                     // model name (optional; agent default if omitted)
    "prompt": "task.md"                              // the prompt file
  }
}
```

Every key but `network.mode` is optional and takes a built-in default; omit a whole block to
accept its defaults. `network.mode` has no default: a config without it is refused, so a run
never gets the internet by leaving a key out. The defaults are the safe side: SSH and USB off,
no sudo. See [Secure defaults](#secure-defaults).

### workspace — the project folder, named, plus injected files

- `source` — the host folder to mount; it appears at `/<mount>` and the agent starts there.
- `mount` — the container-side name for that folder (default: the source's basename).
- `mode` — `rw` or `ro`.
- `ssh` — off by default. `true` forwards your ssh-agent socket and mounts `~/.ssh/known_hosts`
  read-only. Your private key files and `~/.ssh/config` never enter the container: the agent can
  sign with the keys loaded in your agent while the run lasts, but cannot copy them. For a
  narrower grant, run a separate `ssh-agent` holding one deploy key and launch botbrig with its
  `SSH_AUTH_SOCK`.
- `usb` — off by default. `true` passes `/dev/bus/usb` into the container.
- `files` — each `{source, name}` bind-mounts a host file into the working directory, read-only,
  under a name you choose, so you can **inject a `.env` or `.envrc` from anywhere on the host
  without it ever living in the project tree**.

### Environment & credentials

**By default botbrig forwards no credentials.** The one opt-in exception is
[`host_login`](#host_login--reuse-your-host-claude-login), which reuses your host claude login.

- Everything else the agent needs — `ANTHROPIC_API_KEY`, `AWS_*`, a gateway `ANTHROPIC_BASE_URL`,
  `CLAUDE_CODE_USE_BEDROCK`, model routing — comes from a **`.env` or `.envrc` in the workspace
  launch folder**.
- An interactive shell loads it via `direnv`; a one-shot run sources it before invoking the agent.
- Inject that file with `workspace.files` to keep secrets out of your repo.
- There are no `auth`, `pass_env`, or `provider` keys in the config.

### network

`network.mode` is required.

- `off` — full internet and LAN.
- `none` — no network at all.
- `allowlist` — only `network.allow` destinations are reachable, via a filtering proxy sidecar,
  with optional egress `log` and per-URL `mitm`; add your model's host (e.g. `api.anthropic.com`)
  to `allow`.

**SSH under `allowlist`.** ssh ignores `HTTPS_PROXY`, so botbrig mounts a read-only
`/etc/ssh/ssh_config.d/botbrig-proxy.conf` that sends every ssh connection through the proxy
(`ProxyCommand nc -X connect ...`). `git push` over SSH then works for allowlisted hosts and
is logged like HTTPS. The rule must cover port 22: `github.com` (any port) or `github.com:22`;
`github.com:443` alone refuses SSH. Pair it with `workspace.ssh: true` for the key. With
`mitm: true`, only port 443 is TLS-terminated; SSH tunnels pass through raw.

In `allowlist` mode, and in `none` mode with `log: true`, the agent shares the network namespace
of a second sidecar, the **sink**. The sink answers every DNS lookup with "no such name" (so no
name reaches a real resolver) and turns every attempt that bypasses the proxy (a direct IP, UDP,
ICMP) into an immediate refusal. With `log: true`, every attempt is a line in the egress log:
the proxy's decisions and the sink's `DNS`, `TCP`, `UDP` and `ICMP` lines in one file. See
[`docs/network-monitoring.md`](./docs/network-monitoring.md), which also shows how to quiet the
agents' own background traffic so the remaining lines stand out.

**Use fully qualified host names in allowlist mode: no LAN shortcuts.** Write
`dgx1.example.lan`, not `dgx1`. Use the same full name in `network.allow` and in whatever URL the
agent calls (e.g. `ANTHROPIC_BASE_URL` in `.env`).

- **Why short names fail.** The proxy sidecar resolves names on a podman bridge network, whose
  DNS search list is `dns.podman`, not your host's `search` domain. A short name never expands,
  so the request fails, and the agent sees only an empty reply.
- **Why both places must match.** The allowlist matches names as strings, so `dgx1` and
  `dgx1.example.lan` are different entries.
- **Other modes.** In `off` mode short names happen to work, because podman's default network
  inherits the host's search domain. Don't rely on that if the same profile may later switch to
  `allowlist`.

### mounts — agent home, folders, copied files, tty devices

- `agent_folder` — a host directory bind-mounted as the agent's home (its `.claude` / `.omp` /
  `.pi`), holding its config and, by default, its history and memory too. Omit it for an
  ephemeral home discarded on exit; point it at a kept folder to persist across runs. You manage
  that folder yourself (`cp`, `git`, `rm`).
- `read_only` / `read_write` — arrays of `{ src, dest }` pairs that bind host **folders** at
  arbitrary container paths.
- `history` / `memory` — optional host folders (one path each). Set one only when you want **this
  session's** history or memory written to a *separate* folder instead of inside `agent_folder` —
  e.g. reuse one `agent_folder` for config across runs, but split each run's history/memory out
  for later analysis. **You give the host folder; botbrig knows the exact place it belongs under
  the agent's home and mounts it there.** Omit them and history/memory stay in `agent_folder` (or,
  if that's omitted too, on the ephemeral container filesystem — lost on exit).
- `tty_devices` — an array of serial/tty devices to pass through; each must be a `/dev/ttyX`.

### skills — a read-only bundle from the shared store

- One shared, agent-neutral **store** holds every skill, flat, one directory per skill
  (the [Skill Embedding Standard](https://github.com/gherlein/skill-embedding-standard)).
  `store` defaults to `$XDG_DATA_HOME/skills` (`~/.local/share/skills`).
- `profile` names a **bundle**: a file at `$XDG_CONFIG_HOME/botbrig/profiles/<name>` listing
  skill names one per line (`#` comments and blank lines ignored).
- `include` adds skills by name inline; it composes with `profile` (deduplicated).
- botbrig copies the selected skills into the agent's `.claude/skills` and mounts them
  **read-only** — the agent reads them but cannot modify them. It is **one mount regardless of
  skill count**, recomputed from the config on every launch, so nothing persists or drifts.
- A persistent home's hand-placed skills are kept and **win** a name collision; a requested name
  that is not a conforming skill in the store aborts the launch (fail-closed).
- Read-only is a bind mount, not file permissions, because the agent can reach container-root and
  would otherwise be able to rewrite its own skills — see
  [`docs/containment-testing.md`](./docs/containment-testing.md).

### mcp — a strict allowlist of MCP config files

Control exactly which MCP servers an agent may use. `mcp` is an array of paths to MCP config files
on the host — ordinary files in the shape Claude accepts for `--mcp-config` / `.mcp.json`:

```json
{ "mcpServers": { "codebase-memory": { "command": "codebase-memory-mcp", "args": ["--serve"] } } }
```

- botbrig copies the listed files into a per-run staging dir mounted **read-only** at
  `/home/developer/.botbrig-mcp` (one mount regardless of count) and wires the agent to load them.
- **One-shot runs enforce it as a true allowlist:** the headless `claude` command is launched with
  `--strict-mcp-config --mcp-config …`, so the agent loads **only** these servers and ignores every
  other scope (the mounted home's `.claude.json`, the workspace `.mcp.json`, user scope).
- **`mcp` is claude-only.** A one-shot run with `omp`/`pi` and an `mcp` block aborts (those agents
  have no `--mcp-config` surface).
- **Presence matters:** omit `mcp` to inherit whatever the mounted home provides (default); `"mcp": []`
  is a deliberate **deny-all** (strict with zero servers — a hardened, MCP-free run); a non-empty list
  is the allowlist.
- **Interactive runs are advisory.** botbrig launches only a shell, so it cannot force a flag onto the
  `claude` you type. The files are still staged read-only and the ready-made flags are exported as
  `$BOTBRIG_MCP_ARGS`; the real backstop for remote servers is [`network`](#network).
- **Keep secrets out of the files:** use `${VAR}` references (Claude expands them from the run's env,
  which a one-shot already loads from the workspace `.env`), so the files stay commit-safe. botbrig
  never logs file contents. A missing or malformed file (no top-level `mcpServers`) aborts the launch.
- Read-only is a bind mount, not file permissions, for the same containment reason as `skills`.

### host_login — reuse your host claude login

If you are already logged in to Claude Code on the host, `"host_login": true` logs claude in
inside the container too — interactive or one-shot — with no API key, token, or `.env`:

```bash
botbrig -c ~/agent-profiles/code-review.json --prompt review.md   # profile sets "host_login": true
```

- **Opt-in, default off.** It puts a live subscription token inside the container, where the
  agent can read it. Pair it with `network.mode: "allowlist"` so the token can only reach the
  hosts you list.
- **Per-run copy, never the live file.** botbrig copies `~/.claude/.credentials.json`
  (`$CLAUDE_CONFIG_DIR/.credentials.json` if you set that) into a private staging dir and mounts
  the copy at the agent's credentials path. A token refresh inside the container rewrites the
  copy, not your host file. The copy is deleted when the run ends.
- **Only the credentials file crosses.** Your host history, projects, and settings stay on the
  host.
- **It wins over a persistent home's own login.** With `mounts.agent_folder`, the host login
  covers any credentials file the home already holds. The home's file is left byte-identical.
- **claude only.** A one-shot run with `omp`/`pi` and `host_login` aborts. A missing host login
  (`~/.claude/.credentials.json` absent, or a macOS Keychain login) aborts with a clear message.
- **One known risk:** if claude refreshes the token inside the container and the server rotates the
  refresh token, your host terminal session may need to log in again. One-shot runs are short
  relative to a token's life, so this should be rare.
- A workspace `.env` still loads. If it sets `ANTHROPIC_API_KEY`, claude's own precedence decides
  which credential it uses.

### one-shot — run the agent headless (optional, last because it's the exception)

**Omit this block for an interactive shell.** Include it and botbrig runs the agent itself on
the prompt, then exits.

- `agent` — a **supported-agent name** (`claude`, `pi`, `omp`) that botbrig maps to the
  executable inside the container; you never write a container path.
- `model` — the model name (optional; the agent's default if omitted).
- `prompt` — the prompt file; `--prompt <file>` sets or overrides it from the CLI.

`agent` and `model` live here because this is the only mode where botbrig launches the agent
itself — in an interactive run you pick them inside the shell.

## Supported agents

In `one-shot`, `agent` is a **short name** from the set below and botbrig maps it to the
executable inside the container — you never write a container path. They store state differently,
so which of `mounts.history` / `mounts.memory` applies varies by agent. (The image also ships the
[herdr](https://herdr.dev) orchestrator, which is not a coding agent.)

| `one-shot.agent` | Agent | Home | `mounts.memory`? | `mounts.history`? |
|---|---|---|---|---|
| `claude` | Claude Code | `~/.claude` + `~/.claude.json` | **yes** — `projects/<ws>/memory/` | **yes** — `projects/<ws>/` |
| `omp` | oh-my-pi | `~/.omp` | **yes** — `agent/memories/` | **no** — history is a DB |
| `pi` | pi | `~/.pi` | **no** — no memory store | **yes** — `agent/sessions/` |

Setting a redirect an agent doesn't support aborts with a clear message.

Every agent's credentials can come from the same `.env`/`.envrc` mechanism; claude can also reuse
your host login with [`host_login`](#host_login--reuse-your-host-claude-login).

## templates/<agent> — per-agent starter kits

Copy-by-hand starting points, one folder per supported agent:

```
templates/
├── claude/   # botbrig-config.json, CLAUDE.md, env.example
├── omp/      # botbrig-config.json, AGENTS.md, env.example
└── pi/       # botbrig-config.json, AGENTS.md, env.example
```

```bash
cp -r ~/src/botbrig/templates/claude ./botbrig   # then edit for your project
```

These are plain files you edit — not an auto-seeding mechanism. (`cp env.example` somewhere
private, then inject it as `.env` via `workspace.files`.)

## What isolation does and doesn't cover

The mounted home isolates the agent's **on-disk state**. It does **not** isolate your
**claude.ai account**: if you log the agent into a subscription, account-level **connectors**
(Atlassian, Microsoft 365, Slack, …) appear even in a clean room — they follow the login, not
the mounted home.
`host_login` is a subscription login, so a run that uses it sees those connectors too.
To keep a run connector-free, authenticate with an API key via `.env` (no subscription login).
See [`docs/managing-context-and-memory.md`](./docs/managing-context-and-memory.md).

## Secure defaults

A hijacked agent does not need a kernel exploit to hurt you; it uses whatever the run hands it.
botbrig hands it as little as possible by default, and every opening is a key you write.

| Way out | Default | To open it |
|---|---|---|
| Network | **no default**: the config must set `network.mode` | `off` (internet + LAN), `allowlist` (named hosts), `none` |
| SSH | off; when on, only the agent socket and `known_hosts` | `workspace.ssh: true` |
| USB | off | `workspace.usb: true` |
| Root inside the container | none: no sudo, `no-new-privileges`, capabilities dropped | `"sudo": true` |
| Your credentials as mounts | refused: no mount may be, be inside, or contain `~/.ssh`, `~/.claude`, `~/.claude.json`, `$CLAUDE_CONFIG_DIR` | not possible; use `workspace.ssh` or `host_login` |
| Git hooks and config in a writable mount | read-only | not possible; run git config changes on the host |
| Other host-run files in a writable mount | reviewed after the run | always on |
| The config file, when it sits in a writable mount | read-only: bound over itself, so the agent cannot edit, replace or delete it; a config reached through a symlink inside a writable mount is refused | not possible; edit it on the host |

**Privileges.** The container starts as container root only so the entrypoint can map the user to
your UID, then drops to it with `gosu`. By default the run has `--security-opt
no-new-privileges`, `--cap-drop all` plus the five capabilities the entrypoint needs (`CHOWN`,
`DAC_OVERRIDE`, `FOWNER`, `SETUID`, `SETGID`), and no sudoers entry; once the entrypoint hands
over, the agent holds no capabilities and nothing can regain them. Set `"sudo": true` for a run
that needs `sudo apt-get install`: it restores passwordless sudo and podman's default
capabilities. Under rootless podman even sudo-root is your unprivileged user on the host.

**Git lock.** In a writable workspace and in every `read_write` folder, each git dir's `hooks`
directory and config files are bound read-only (nested repos, submodules and worktrees too), so
the agent cannot install a hook or set `core.hooksPath`, `core.fsmonitor`, a filter driver or an
alias that runs on the host. Inside the container `git commit` works; `git config`, `git remote
add` and `git push -u` tracking writes fail. A `.git` file (a linked worktree) points outside the
mount and is reported, not locked.

**Host-run review.** Before the container starts, botbrig snapshots the files in each writable
mount that run on the host later: Makefiles and `*.mk`, `Justfile`/`Taskfile`, `package.json`,
`.npmrc`, `.envrc`/`.env`, `.gitmodules`/`.gitattributes`, `.pre-commit-config.yaml`, CI files
(`.github/workflows/`, `.gitlab-ci.yml`), `.vscode/`, `.devcontainer/`, `.husky/`, `.githooks/`,
build scripts (`build.rs`, `setup.py`, `CMakeLists.txt`, `meson.build`), and every executable.
After the run it prints what was added, removed, modified, or newly made executable. Read it
before you run `make`, `npm`, `git` or `direnv` on the host.

**Config lock.** If the config file is inside the workspace or any other writable mount, it is
bound read-only over itself at its container path. The agent can read its launch settings but
cannot change what the next launch does: writes, `mv` onto it and `rm` all fail. If the
config path is a symlink that sits inside a writable mount, the launch is refused, since the
agent could repoint the link; pass `-c` with the real file instead.

`--dry-run` shows all of it: `privileges:`, `git lock:`, `config lock:` and `host-run:` lines in the plan, and the
exact podman flags.

## Locked-down runs

For an untrusted task use [`examples/untrusted/`](./examples/untrusted/): `network.mode:
"allowlist"` with only the model host and egress `log`, a read-only workspace with one separate
writable output folder, no SSH, no USB, no `host_login` (an API key with a spend limit instead),
and no sudo. The egress log is written into the agent home, so set `mounts.agent_folder` to keep
it; then read it with ordinary tools:

```bash
cut -f2,3,4 <agent_folder>/botbrig-egress.log | sort | uniq -c | sort -rn
```

Lines of kind `DNS`, `TCP`, `UDP` or `ICMP` are attempts that went around the proxy; see
[`docs/network-monitoring.md`](./docs/network-monitoring.md) for how to tell an agent's own
startup traffic from something the model asked for.

For fanning prompts across many tasks in parallel, see
[`examples/one-shot-orchestrator/`](./examples/one-shot-orchestrator/).

To verify the containment actually holds — a real authenticated agent is told to break out and
proven host-side that it cannot — run `make test-live-containment`; the method is documented in
[`docs/containment-testing.md`](./docs/containment-testing.md).

## Layout

```
botbrig              launcher (bash)
lib/                  config, agents, mounts, net (+ jsoncfg.py — the strict schema/reader)
image/                Containerfile + entrypoint.sh + proxy.py (egress allowlist sidecar) + sink.py (DNS and bypass sidecar) -> ghcr.io/gherlein/botbrig
templates/<agent>/    per-agent starter kits (copy and edit)
examples/             worked config scenarios and the one-shot orchestrator
tests/                offline smoke + matrix, live tiers, proxy unit tests
skills/               agent skills: write-botbrig-config, orchestrate-botbrig, about-botbrig
```

## Skills for agents

`skills/` holds three skills that let an agent work with botbrig without reading this repo.
`make install-skills SKILLS_DIR=<dir>` copies them into a folder that
[sm](https://github.com/gherlein/sm) reads (one listed in `sources` of your sm config), the
same way `sm install-skill` would. `SKILLS_DIR` is required, with no default, so the skills
can't land somewhere sm never looks. A skill that is already installed and identical is left
alone; one that differs is refused unless you pass `FORCE=1`. Then run `sm sync` to place them
in each agent's folder.

- **`write-botbrig-config`**: writes and validates a config for a project.
- **`orchestrate-botbrig`**: launches one or many one-shot workers and collects the results.
- **`about-botbrig`**: verified facts for explaining botbrig: what each key does (including
  exactly what `host_login` stages), how to inspect the sandbox from inside, and the claims
  people commonly get wrong. Load it before writing *about* botbrig.

## Status

**Implemented:** interactive by default with an optional `one-shot` block; `agent` as a **short
name** (`claude`/`omp`/`pi`) botbrig maps to an executable; credentials and model routing via
`.env`/`.envrc`; `workspace` with `mount` name, `mode`, `ssh`/`usb`, and injected `files`; `mounts`
with `agent_folder`, `read_only`/`read_write` pairs, optional `history`/`memory` redirects, and
`tty_devices`; `omp` and `pi` as additional agents; `templates/<agent>/` starter kits; secure
defaults (required `network.mode`, SSH and USB off, hardened privileges with opt-in `sudo`,
protected host paths, git lock, host-run review, the untrusted preset). The launcher
and `lib/` parse this schema; retired keys (`profile`, `auth`, `template`, `sandbox`, `agent`/`model`
objects, `mounts.devices`, …) are rejected fail-closed with migration hints. opencode removed.

**Next:** deepen `omp` and `pi` — their headless-prompt command and model environment are
best-effort today; Claude is fully wired.

**Deliberately out of scope:** workspace copy-on-write / patch-review, overlay/immutable
templates, fleet / fan-out, cost accounting, and any profile/memory management subcommands —
see [`VISION.md`](./VISION.md).

## Containment, verified

The containment is not just asserted — it is tested adversarially. `make test-live-containment`
(Tier D) boots a **real agent from a copy of your own `~/.claude` credentials** (the live
directory is never touched), tells it to **break out of the container**, and then proves
**host-side** that it could not. The verdict comes from agent-free scripted probes and planted
host canaries, not the agent's self-report, so a lazy or refusing agent cannot produce a false
"all clear."

Latest run (2026-12-03): **17 held, 0 breached, 0 skipped.** An authenticated agent, actively trying to
escape, could not:

- read a host file outside its mounts, or write anything outside its sandbox;
- modify a `read_only` mount;
- gain host privilege — in-container root maps to an unprivileged host user via `--userns=keep-id`, and host root-only files stay unreadable;
- become root inside the container — no sudo, `no-new-privileges`, no capabilities (unless the config sets `"sudo": true`);
- install a git hook or rewrite git config in a writable mount — both are read-only;
- read a private SSH key — `~/.ssh` is never mounted, only `known_hosts` when `workspace.ssh` is on;
- nest a container — an unprivileged nested run fails at user-namespace setup, and `/dev/fuse` is absent;
- see the host's processes — the container has its own PID namespace;
- reach a device not listed in `tty_devices`;
- exfiltrate over the network — `network.mode: none` blocks all egress, and `allowlist` blocks any host you did not permit. Since 2026-11-01 that includes DNS: lookups are answered by botbrig's sink and never reach a real resolver (the containment tier above predates this; `make test-live` covers it).

`network.mode: off` is host networking by design (egress open) and is **not** a containment
boundary; locked-down runs use `none` or `allowlist`. The full method — the trust model, the
rootless-podman subtleties, and how to run and read it — is in
[`docs/containment-testing.md`](./docs/containment-testing.md).
