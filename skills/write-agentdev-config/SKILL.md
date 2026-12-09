---
name: write-agentdev-config
description: >-
  Use when writing or changing an agentdev configuration profile (agentdev-config.json)
  for a project: "set up agentdev for this repo", "write an agentdev config", "make a
  profile so the agent can build and push this", "lock this run down", "the agent needs
  npm / Go modules / crates / PyPI / git push", "run this untrusted repo in agentdev",
  "make a one-shot profile for this task". Covers inspecting the project, choosing the
  network allowlist, mounts, SSH, persistence, one-shot vs interactive, and validating
  the file with --dry-run. Not for launching or orchestrating runs (see
  orchestrate-agentdev).
---

# Writing an agentdev config profile

An agentdev config is one JSON file that defines a whole run: which folder the agent sees,
what it can reach on the network, what persists, and whether it runs interactively or
headless. The launcher validates it **fail-closed**: an unknown key, a wrong type, or a bad
value aborts before anything starts. Every opening (network, SSH, USB, sudo, credentials)
is a key you write, so write only the ones the project needs.

## Procedure

### 1. Inspect the project

Read what is there before asking anything:

| Look for | It tells you |
|---|---|
| `package.json`, `go.mod`, `Cargo.toml`, `pyproject.toml` / `requirements.txt`, `Gemfile` | which package registries go in `network.allow` |
| `git remote -v` | whether pushes use SSH (`git@host:`) or HTTPS, and which host |
| `.env`, `.envrc`, `env.example` | where credentials live; never copy their values into the config |
| `Makefile`, `justfile`, CI files | build steps that download things (toolchains, containers, assets) |
| An existing `agentdev-config.json` | edit it rather than replace it; keep the owner's choices |
| `/dev/ttyUSB*`, `/dev/ttyACM*` in use, embedded tooling | `mounts.tty_devices` |

### 2. Ask only the decisions that are the user's

Settle these with the user if the request doesn't already answer them. Propose a default for
each rather than asking open questions:

1. **Trust.** Is this the user's own code, or a repo, prompt or skill they don't trust? The
   untrusted answer means a read-only workspace, one writable output folder, no SSH, no
   `host_login`, and logging on (see the untrusted preset below).
2. **Interactive or one-shot.** A shell they drive (omit `one-shot`), or a headless task with a
   prompt file that exits when done (`one-shot` block).
3. **Persistence.** Should the agent's home (settings, memory, history) survive between runs?
   Yes means `mounts.agent_folder`; no means omit it.
4. **Credentials.** Host Claude login (`host_login: true`, claude only), or an API key from a
   `.env` injected with `workspace.files`.
5. **Pushing.** Does the agent need to `git push`? Over SSH that means `workspace.ssh: true`
   plus the git host on port 22 in the allowlist.

### 3. Write the file

Start from the smallest config that works and add only what step 1 and 2 require. Put it at
the project root as `agentdev-config.json` (picked up automatically when agentdev runs from
that folder), or anywhere and select it with `agentdev -c <path>`.

### 4. Validate it

```bash
agentdev -c <path> --dry-run
```

This validates the schema, resolves every path, and prints the settled plan and the `podman`
command without starting anything. Read the plan back: the workspace path and mode, the
network line, each mount, and the privileges line should match what you intended. Fix any
error it names and run it again. Never hand over a config that has not passed `--dry-run`.

### 5. Tune the allowlist from the egress log

An allowlist you guessed is rarely complete. Turn on `network.log` (it needs
`mounts.agent_folder` to keep the log), have the user do one real run, then read the denials:

```bash
grep -P '\tDENY\t' <agent_folder>/agentdev-egress.log | cut -f3,4 | sort | uniq -c | sort -rn
```

Add a host only when its denial broke something the user wants. Some denials are background
traffic the run doesn't need.

## Schema

Every key except `network.mode` is optional. Keys starting with `//` are comments and may
appear at any level. Relative paths resolve against **the config file's directory**, not the
current directory; `~` expands to the home directory, and `$VARS` do not expand.

```jsonc
{
  "image": "ghcr.io/gherlein/agentdev:latest",       // default shown; pin by @sha256 digest for reproducibility
  "workspace": {
    "source": ".",            // host folder; default "."
    "mount": "work",          // appears at /work; default: basename of source
    "mode": "rw",             // rw | ro
    "ssh": false,             // forward the ssh-agent socket + ~/.ssh/known_hosts (ro); never key files
    "usb": false,             // pass /dev/bus/usb
    "files": [ { "source": "~/vault/proj.env", "name": ".env" } ]  // host file -> working dir, read-only
  },
  "network": {
    "mode": "allowlist",      // REQUIRED: none | allowlist | off
    "allow": ["api.anthropic.com"],   // host, host:port, *.host, host/path-prefix
    "log": false,             // egress log in agent_folder
    "mitm": false             // TLS interception, only needed for path rules on HTTPS
  },
  "mounts": {
    "agent_folder": "~/.agentdev/homes/proj",            // persistent agent home; omit = discarded on exit
    "read_only":  [ { "src": "~/ref", "dest": "/ref" } ], // folders only
    "read_write": [ { "src": "./out", "dest": "/out" } ],
    "history": "./history",   // redirect this session's history (claude, pi)
    "memory":  "./memory",    // redirect this session's memory (claude, omp)
    "tty_devices": ["/dev/ttyUSB0"]                       // must match /dev/ttyX
  },
  "skills": { "store": "~/.local/share/skills", "profile": "backend", "include": ["git-ops"] },
  "mcp": ["~/.config/agentdev/mcp/server.json"],          // omit = inherit; [] = no servers
  "host_login": false,        // per-run copy of the host claude login (claude only)
  "sudo": false,              // passwordless sudo; lifts no-new-privileges
  "one-shot": { "agent": "claude", "model": "claude-opus-5-5", "prompt": "task.md" }  // omit = interactive
}
```

The real file must be plain JSON: no `//` line comments, only `"//"` keys.

## Network

Choose the mode by what the run must reach:

- **`none`**: nothing. Right for pure reading or analysis when the model is reached some other
  way, which is rare. With `log: true` every attempt is still recorded.
- **`allowlist`**: only listed destinations, through a proxy. **The default choice.**
- **`off`**: full internet and the user's LAN. Only when the user asks for it and the code is
  their own.

Allowlist rules match host names as strings:

- Use **fully qualified names**: `dgx1.example.lan`, never `dgx1`. Short names never resolve
  under allowlist, and the same full name must appear in the URL the agent calls.
- A host with no port allows every port; `host:443` allows only that port.
- `*.example.com` matches subdomains, not `example.com` itself.
- A path rule (`example.com/skills/`) works for plain HTTP; for HTTPS it needs `mitm: true`.
- SSH goes through the proxy too: `github.com` or `github.com:22` allows `git push` over SSH,
  while `github.com:443` alone refuses it.

Hosts by need:

| Need | Allow |
|---|---|
| Claude Code (API key or host login) | `api.anthropic.com` |
| Host login token refresh | `platform.claude.com` (add if a refresh is denied in the log) |
| GitHub clone, fetch, push, API | `github.com`, `api.github.com`, `codeload.github.com`, `*.githubusercontent.com` |
| npm / pnpm / yarn | `registry.npmjs.org` |
| Go modules | `proxy.golang.org`, `sum.golang.org` |
| Rust crates | `index.crates.io`, `static.crates.io` |
| PyPI (pip, uv) | `pypi.org`, `files.pythonhosted.org` |
| Debian packages (needs `sudo: true`) | `deb.debian.org` |

A model endpoint on the LAN or a gateway (`ANTHROPIC_BASE_URL` in `.env`) needs its own full
host name in the list.

## Rules the launcher enforces

These abort the run, so get them right the first time:

- **No mount may be, be inside, or contain** `~/.ssh`, `~/.claude`, `~/.claude.json` or
  `$CLAUDE_CONFIG_DIR`. That includes `workspace.source`: never use the home directory itself
  as the workspace. Keys come in through `workspace.ssh`; the login through `host_login`.
- `network.mode` must be present.
- `mcp` and `host_login` work only with claude. A one-shot run with `omp` or `pi` and either
  key aborts.
- `mounts.history` is supported by claude and pi; `mounts.memory` by claude and omp. Setting
  one an agent doesn't support aborts.
- `mounts.tty_devices` entries must be `/dev/ttyX` nodes.
- Every `skills` name must exist in the store, and every `mcp` file must exist and hold a
  top-level `mcpServers`.

Retired keys from older configs (`agent`, `model`, `prompt`, `profile`, `auth`, `sandbox`,
`mounts.devices` and others) are refused with a message naming the replacement. Translate them
when updating an old file; don't keep them.

## Secrets

The config itself holds no secrets and should stay safe to read. Credentials go in a `.env`
or `.envrc` that the agent loads at the workspace root:

- Keep the file outside the project and inject it with `workspace.files`
  (`{ "source": "~/vault/proj.env", "name": ".env" }`), so it never lands in the repo.
- MCP config files should reference `${VAR}`s rather than hold tokens.
- A config at the project root that sets `host_login`, absolute home paths, or a personal
  allowlist is personal. Suggest adding it to `.gitignore` unless the user means to share it.
- A config inside a writable mount is bound read-only over itself, so the agent cannot edit it.
  Don't make the project's `agentdev-config.json` a symlink: a symlinked config inside a
  writable mount is refused, because the agent could repoint the link.
- To explain what a config does (to the user, or in writing), load `about-agentdev`.

## Starting points

**The user's own repo, interactive, can push over SSH:**

```json
{
  "workspace": { "source": ".", "mount": "work", "ssh": true },
  "network": { "mode": "allowlist", "allow": ["api.anthropic.com", "github.com", "registry.npmjs.org"] },
  "host_login": true
}
```

The user loads only the key the agent should use into the agent they launch from, and can
limit it to one host: `ssh-add -h github.com ~/.ssh/id_github`.

**Persistent home with a log, for tuning the allowlist:**

```json
{
  "workspace": { "source": ".", "mount": "work" },
  "network": { "mode": "allowlist", "allow": ["api.anthropic.com", "proxy.golang.org", "sum.golang.org"], "log": true },
  "mounts": { "agent_folder": "~/.agentdev/homes/myproject" }
}
```

**Untrusted repo, prompt or skill, one-shot:**

```json
{
  "//": "Untrusted: read-only source, one writable output, no SSH, no host login, logged.",
  "workspace": {
    "source": "./work", "mount": "work", "mode": "ro",
    "files": [ { "source": "./secret.env", "name": ".env" } ]
  },
  "network": { "mode": "allowlist", "allow": ["api.anthropic.com"], "log": true },
  "mounts": { "agent_folder": "./home", "read_write": [ { "src": "./out", "dest": "/out" } ] },
  "mcp": [],
  "one-shot": { "agent": "claude", "prompt": "task.md" }
}
```

Use an API key with a spend limit in `secret.env` here, not the user's subscription login.

## Report back

When done, tell the user:

- the path of the config and how to run it (`agentdev` from that folder, or `agentdev -c <path>`)
- each opening it grants (network hosts, SSH, writable mounts, host login, sudo) and why
- that `--dry-run` passed, or what still needs their input (for example a `.env` to create)
