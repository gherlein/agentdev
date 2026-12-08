# Example: an untrusted run

The preset for work you do not trust: a repo someone sent you, a prompt built from outside text,
a skill you are evaluating. It closes every way out agentdev knows about, not only the network.

This folder is a whole **profile**: the launch config and the agent's home, side by side.

```text
untrusted/
├── agentdev-config.json      the launch: workspace, network, home, output folder, one-shot
├── home/                     what the agent sees as ~ (mounted at /home/developer)
│   └── .claude/
│       ├── CLAUDE.md         instructions for every run of this profile
│       └── settings.json     Claude Code settings for this profile
├── work/                     the project (read-only to the agent)
├── out/                      the only folder the agent can write to on the host
└── .gitignore                keeps secrets, the task and run data out of git
```

```bash
cd examples/untrusted
cp /path/to/spend-capped.env ./secret.env  # ANTHROPIC_API_KEY=... ; never inside work/ or home/
echo "do the task" > task.md
agentdev --dry-run                          # inspect the settled plan
agentdev                                    # runs claude headless on task.md, then exits
```

To use it on a real project, copy the folder and point `workspace.source` at the project:

```bash
cp -r examples/untrusted ~/.agentdev/profiles/untrusted
# edit ~/.agentdev/profiles/untrusted/agentdev-config.json: "source": "~/src/suspect-repo"
agentdev -c ~/.agentdev/profiles/untrusted/agentdev-config.json
```

## What each setting closes

| Key | Value | What it closes |
|---|---|---|
| `workspace.mode` | `ro` | the agent cannot plant code in the project that you later run on the host (Makefile targets, git hooks, CI files) |
| `mounts.read_write` | `./out -> /out` | the one writable host folder; agentdev prints a host-run review of it after the run |
| `workspace.ssh` / `usb` | `false` | no ssh-agent socket (no signing as you), no USB devices |
| `workspace.files` | `secret.env -> .env` | the API key is injected without living in the project or the home |
| `host_login` | `false` | your subscription login token never enters the container |
| `sudo` | `false` | no sudo, `no-new-privileges`, capabilities dropped: the agent stays an unprivileged user |
| `network.mode` | `allowlist` | **only** `api.anthropic.com` is reachable, through a filtering proxy; DNS and direct connections are refused |
| `network.log` | `true` | every egress attempt is recorded in `home/agentdev-egress.log` |
| `mounts.agent_folder` | `./home` | this profile's home, kept so you can read the log and transcripts; never your real `~/.claude` |
| `one-shot` | `claude` on `task.md` | runs headless, then exits |

## What it does not close

- **The API key can still leave.** The agent can read the injected `.env`, and the allowlisted
  host is a channel: anything it sends to the model API is outside your machine. Use a key from a
  workspace with a **spend limit**, set in the Anthropic Console, and revoke it if a run looks
  wrong.
- **`out/` is writable.** Treat what lands there as untrusted output. Read the host-run review
  agentdev prints after the run, and do not run anything from `out/` without reading it.
- **The home is persistent.** A hostile run can leave instructions in `home/.claude/` (settings
  hooks, `CLAUDE.md`, memory) for the next run. After a run you did not like, reset the home:
  `git -C examples/untrusted clean -xdf home/` (or `rm -rf` the run data and keep the seed files).
- **Kernel escape.** The container shares the host kernel. Rootless podman, the default seccomp
  filter, no capabilities and `no-new-privileges` make an escape hard, and an escape lands as your
  unprivileged user, not root. A user-space kernel such as gVisor would add a layer; see
  [`docs/superpowers/plans/2026-12-03-runtime-isolation-spike.md`](../../docs/superpowers/plans/2026-12-03-runtime-isolation-spike.md).

Add hosts to `network.allow` only when a task needs them; every host you add can receive data.
Read the egress log with:

```bash
cut -f2,4 home/agentdev-egress.log | sort | uniq -c | sort -rn
```
