---
name: about-botbrig
description: >-
  Use when explaining, describing or writing about botbrig, or when checking what an
  botbrig sandbox does and doesn't protect: "what does host_login do", "what does
  this botbrig-config.json mean", "am I running inside botbrig", "can the agent edit
  its own config", "can the agent read my .env", "how is botbrig different from
  localdev", writing a blog post, README or review that describes botbrig. Gives the
  verified meaning of every config key, how to inspect the sandbox from inside, and the
  claims that are commonly gotten wrong. Not for writing a config (see
  write-botbrig-config) or launching runs (see orchestrate-botbrig).
---

# About botbrig: facts for explaining it accurately

botbrig runs a coding agent (Claude Code, `omp` or `pi`) inside a rootless podman
container. One JSON file, `botbrig-config.json`, sets up the whole run. The launcher is a
bash script on the host. It validates the file **fail-closed** (an unknown key, a wrong
type or a bad value stops the launch), then starts the container. By default you get an
interactive shell and run the agent yourself. If the config has a `one-shot` block, botbrig
runs the agent headless on a prompt file and exits.

Everything below matches the code as of this skill's version. If you are describing a
specific config, run `botbrig -c <file> --dry-run` on the host. It prints the resolved
plan, and that plan is more reliable than reasoning about the JSON. If you can't verify a
claim, say so and don't guess.

## Am I inside botbrig? What did this run give me?

From inside the container:

| Check | Inside botbrig |
|---|---|
| Shell prompt | starts with `[botbrig]` |
| `echo $BOTBRIG` | `1` (the image's shell profile sets it, along with `container=podman`) |
| `echo $BOTBRIG_WORKDIR` | the workspace path, e.g. `/work` |
| `whoami` / `$HOME` | `developer` / `/home/developer` (your host UID mapped in) |
| `cat ~/mounts` | a read-only list of every mount this run has (source -> target, ro/rw) |
| `echo $HTTPS_PROXY` | set in `allowlist` mode: all web traffic goes through the proxy |
| `echo $SSH_AUTH_SOCK` | `/ssh-agent` only when `workspace.ssh` is on |
| `sudo -n true` | fails unless the config sets `"sudo": true` |

The config file itself is on the host. If it sits in the workspace (the usual
`./botbrig-config.json`), you can read it at `$BOTBRIG_WORKDIR/botbrig-config.json`, but it
is mounted read-only, so you cannot change it.

## Every config key, in plain words

| Key | What it does | What it does *not* do |
|---|---|---|
| `image` | Container image to run. Default `ghcr.io/gherlein/botbrig:latest`. | Nothing is built at launch. |
| `workspace.source` / `.mount` | Mounts a host folder at `/<mount>`; the agent starts there. | Doesn't copy it: edits land on the host right away. |
| `workspace.mode` | `rw` (default) or `ro`. | |
| `workspace.ssh` | Forwards the host's ssh-agent socket and mounts `~/.ssh/known_hosts` read-only. The agent can sign with the loaded keys while the run lasts. | Never mounts private key files or `~/.ssh/config`, so keys can't be copied out. |
| `workspace.usb` | Passes `/dev/bus/usb` through. | |
| `workspace.files` | Bind-mounts a host file into the workspace, read-only, under a name you choose. Usually a `.env` kept outside the repo. | Doesn't hide it: the agent can **read** it. It only keeps the file out of the repo. |
| `network.mode` | **Required, no default.** `none`: no network. `allowlist`: only listed hosts, through a proxy. `off`: full internet and LAN. | `off` is not a security boundary. |
| `network.allow` | Host rules: `host`, `host:port`, `*.host`, `host/path`. Names are matched as strings, so they must be fully qualified. SSH also goes through the proxy. | No IP rules. Path rules on HTTPS need `mitm`. |
| `network.log` | Writes every egress attempt, allowed or denied, to `botbrig-egress.log` in `mounts.agent_folder`. Without an agent folder the log is thrown away when the run ends. | |
| `network.mitm` | TLS interception, so path rules work for HTTPS. | |
| `mounts.agent_folder` | A host folder used as the agent's home (`.claude`, `.claude.json`, `.omp`, `.pi`). Settings, memory and history persist there. If omitted, the home is thrown away when the run ends. | Never your real `~/.claude`: the launcher refuses that path. |
| `mounts.read_only` / `read_write` | Extra host folders at any container path. | |
| `mounts.history` / `memory` | Send this run's history or memory to a separate host folder. | Not every agent has both. Asking for one the agent lacks stops the launch. |
| `mounts.tty_devices` | Serial devices passed through (`/dev/ttyX` only). | |
| `skills` | Copies named skills from the shared store and mounts them **read-only** in `.claude/skills`. | The agent can't change its own skills. |
| `mcp` | A list of MCP config files. In one-shot runs it is enforced (`--strict-mcp-config`): only these servers load. `[]` means none. | In interactive runs it is advisory, because botbrig can't force flags onto the `claude` you type. |
| `host_login` | See below. | |
| `sudo` | Passwordless sudo and podman's default capabilities inside. | Still not host root: rootless podman maps it to your unprivileged user. |
| `one-shot` | `{agent, model, prompt}`: botbrig runs the agent headless on the prompt, then exits. Without it the run is interactive. | |

Keys starting with `//` are comments. Relative paths resolve against the config file's own
folder.

### `host_login: true`, exactly

It logs Claude Code in inside the container using **your existing host login**, so you
don't need an API key or a `.env`.

1. At launch, botbrig copies the host's `~/.claude/.credentials.json` (or
   `$CLAUDE_CONFIG_DIR/.credentials.json`) into a private temporary folder (mode 0700, file
   0600).
2. It bind-mounts **only that copy** at `/home/developer/.claude/.credentials.json`.
3. If claude refreshes the token during the run, it rewrites the copy. The host file is
   untouched.
4. When the run ends, botbrig deletes the copy.

What that means:

- Only the credentials file goes in. Host history, projects, settings and hooks stay on the
  host.
- The token is **live and readable by the agent**, which is why it's off by default. Pair
  it with `network.mode: "allowlist"` so the token can only reach hosts you listed.
  `platform.claude.com` is in many allowlists so that token refreshes work.
- It is a subscription login, so claude.ai account connectors (Slack, M365 and so on) show
  up in the container too. If you want a run without connectors, use an API key instead.
- If the server rotates the refresh token during a long run, the host session may have to
  log in again.
- Claude only. A one-shot `omp` or `pi` run with `host_login` is refused. If there's no host
  login (or it lives in the macOS Keychain), the launch stops with a clear error.

## Claims people get wrong

| Claim | Fact |
|---|---|
| "The agent can edit its own launch settings." | **False.** If the config file is inside any writable mount (the workspace, a `read_write` folder, the agent home), botbrig binds it **read-only over itself** (the "config lock"). Writing to it, `mv` onto it and `rm` all fail inside the container. A config reached through a symlink that sits inside a writable mount is refused at launch, because the agent could repoint the link. This is separate from the git lock, which makes **`.git/config`** and **`.git/hooks`** read-only. |
| "The config lock protects everything the launch reads." | **Not quite.** It covers the config file itself. Files the config *names* (an `mcp` JSON file, a `one-shot.prompt`, a skills profile) are protected only if they sit outside writable mounts or in a read-only one. Keep those outside the workspace when that matters. |
| "The agent can't see my secrets." | **False.** A `.env` injected with `workspace.files` is read-only but **readable**. So are a `host_login` token and anything in the workspace. botbrig limits where secrets can be *sent* (the allowlist), not whether they can be read. |
| "The agent uses my `~/.claude`." | **False.** The launcher refuses any mount that is, sits inside, or contains `~/.claude`, `~/.claude.json`, `$CLAUDE_CONFIG_DIR` or `~/.ssh`. `host_login` lets in one file, and only as a copy. |
| "Allowlist mode just sets a proxy variable." | **Incomplete.** The agent also shares a network namespace with a "sink" sidecar. The sink answers every DNS lookup with "no such name" and refuses any direct-IP, UDP or ICMP attempt, so ignoring `HTTPS_PROXY` gets the agent nowhere. |
| "Permissions prompts are on inside." | Usually **off**. One-shot runs launch claude with permissions skipped. The container is the boundary. |
| "The agent can install git hooks to run on the host." | **No.** Hooks dirs and git config files are bind-mounted read-only, including nested repos, submodules and worktrees. Other files the host runs later (Makefiles, `package.json`, `.envrc`, CI files, executables) are snapshotted before the run, and any changes are reported after it. |
| "Root in the container is root on the host." | **No.** By default there's no sudo, `no-new-privileges` is set, and all capabilities are dropped. Even with `sudo: true`, rootless podman maps container root to your unprivileged user. |
| "It needs Docker." / "Docker would work too." | **Neither.** It needs rootless podman and python3, and Docker does not work today. See below. |

## Podman, not Docker

botbrig requires **rootless podman**. Docker is not supported, and it can't be swapped in by
aliasing `docker` as `podman`. This is checked against the code:

- **`podman` is hard-coded.** The launcher and `lib/net.sh` call `podman` directly (`run`,
  `network create`, `inspect`, `exec`, `logs`, `rm`). There is no variable to choose another
  container command.
- **`--userns=keep-id`** maps the container user to your host UID, so files the agent writes
  in the workspace and agent home are owned by you. Docker has no equivalent flag. Rootful
  Docker would leave root-owned files in your folders, which breaks the plain-folder model.
- **The allowlist network** uses `podman network create --internal --disable-dns`. Docker has
  `--internal` but not `--disable-dns`, and the proxy and sink sidecars were only tested under
  podman.
- **No root daemon.** With rootless podman, even root inside the container is your
  unprivileged user on the host. A rootful Docker daemon gives up that guarantee.

Rootless Docker keeps the ownership model, so it could be supported later, but that would
take code changes and testing. Right answer for a reader: "podman is required; Docker is not
supported."

From inside you can't see the launcher's source, but this section is the answer. podman
also creates `/run/.containerenv` in every container it runs.

## Known limits worth saying out loud

- Anything readable in the container (the workspace, `.env`, a `host_login` token) can be
  sent to any host on the allowlist. So keep the allowlist short.
- `network.mode: "off"` gives the agent the internet and your LAN. It is not containment.
- Interactive runs can't enforce the `mcp` allowlist.
- Files the config refers to (MCP configs, the prompt) are not locked if they sit in a
  writable mount.
- A subscription login brings the account's connectors along.

## Where to read more

In the botbrig repo (`github.com/gherlein/botbrig`): `README.md` covers every key, and
`docs/DESIGN-host-login.md`, `docs/network-monitoring.md` and `docs/containment-testing.md`
give the method and results of the escape tests. `examples/` has worked configs, including
the locked-down `untrusted` preset.
