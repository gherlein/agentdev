# Runtime Isolation Spike (gVisor runsc vs libkrun krun) Implementation Plan

> **Status: parked (2026-12-03).** A review of the existing design found that the realistic ways
> out were the defaults (SSH keys mounted, network open, a writable workspace the host later runs,
> sudo inside), not a kernel escape. Those were closed first (VISION §5a). Revisit this spike when
> untrusted runs happen unattended, at volume, or for other people.

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Find out, with evidence, whether the agent container can run under a stronger
isolation runtime (gVisor `runsc` or libkrun `krun`) while staying on rootless podman and keeping
every agentdev guarantee, and at what performance cost.

**Architecture:** A spike branch adds one environment hook, `AGENTDEV_RUNTIME`, which puts
`--runtime <value>` on the agent's `podman run` only. The proxy and sink sidecars stay on the
default runtime (crun). The existing test tiers (`make test`, `make test-live`,
`make test-live-containment`) are then run unchanged under each runtime, plus a fixed benchmark
set. The deliverable is a findings document with a go/no-go per runtime. The hook is not merged to
`main`; if a runtime passes, a separate design (config key, validation, docs) follows.

**Tech Stack:** bash launcher, rootless podman 4.9.3 (netavark, pasta), crun 1.14.1, gVisor
`runsc`, libkrun + libkrunfw + crun built with libkrun support.

**Spec:** this plan carries its own acceptance criteria (Decision Criteria below). Background:
`VISION.md` (sections 5 and N1/N2), `DESIGN.md` (Network), `docs/containment-testing.md`,
`docs/network-monitoring.md`.

## Global Constraints

- Rootless podman only. No rootful podman, no Docker, no `sudo podman`.
- `--userns=keep-id` stays. Files the agent writes into mounts must be owned by the host user (N2).
- Only the agent container changes runtime. Proxy and sink stay on crun.
- All builds and tests go through the Makefile (`make build`, `make test`, `make test-live`, `make test-live-containment`). Never skip or stub a test; a test that fails under a runtime is a recorded finding, not something to edit away.
- Host-level installs (`apt`, writing under `/usr/local`, `/etc`) are done by the operator in their own terminal; the agent prints the commands and waits.
- Work happens on branch `spike/runtime-isolation`. Nothing from it merges to `main` without a follow-up design.

## Host facts recorded on 2026-12-03

| Fact | Value | Why it matters |
|---|---|---|
| OS / kernel | Ubuntu 24.04, 6.17.0-1033-oem, x86_64, 32 CPUs | baseline |
| podman / crun | 4.9.3 / 1.14.1 | crun features: `+SYSTEMD +SELINUX +APPARMOR +CAP +SECCOMP +EBPF +WASM:wasmedge +YAJL`, **no `+LIBKRUN`** |
| libkrun | not in apt (`apt-cache policy libkrun` empty) | krun needs a source build (Task 3) |
| `/dev/kvm` | `crw-rw----+ root kvm`; user is in `kvm` | krun can run rootless |
| `kernel.apparmor_restrict_unprivileged_userns` | `1` | most likely obstacle for rootless runsc (Task 2) |
| network backend | netavark; pasta and slirp4netns present | |

## Decision Criteria

A runtime is **GO** only if every row passes. Any FAIL is **NO-GO** unless the finding names a
specific, bounded fix; then it is **GO-WITH-CHANGES**, and the fix is listed.

| # | Criterion | Pass means |
|---|---|---|
| D1 | Runs rootless | agent container starts under the runtime with no root-owned process on the host beyond what crun already uses |
| D2 | Really isolated | proof the agent is not on the host kernel (runsc: `dmesg` shows gVisor boot lines; krun: `uname -r` differs from host's `6.17.0-1033-oem`) |
| D3 | Entrypoint works | usermod, home-path symlink, CA bundle rebuild and `gosu` all succeed; `id -u` in the container equals host `id -u` |
| D4 | Ownership (N2) | a file created by the agent in the workspace, home, and a `read_write` volume is owned by host `uid:gid` |
| D5 | Read-only holds | writes to `workspace.mode: "ro"`, skills, and MCP mounts fail |
| D6 | Network `none` | no route out; with `network.log`, attempts are logged by the sink |
| D7 | Network `allowlist` | allowed host reachable through the proxy; denied host refused and logged; direct-IP bypass refused **and logged by the sink**; DNS lookups get NXDOMAIN and are logged |
| D8 | Tier B | `make test-live` passes with `AGENTDEV_RUNTIME` set, with no edits to the tests |
| D9 | Tier D | `make test-live-containment` reports zero BREACHED |
| D10 | Performance | each benchmark within 2x of crun; cold start within 5 s of crun |
| D11 | Install cost | install steps fit in a short documented prerequisite list for a Linux user |

D10's 2x threshold and 5 s start budget are a starting point for the conversation, not
requirements from VISION; the findings document reports raw numbers so the operator decides.

Devices (`workspace.usb`, `mounts.tty_devices`) are **not** a pass criterion. Record what each
runtime does with them; the expected outcome is that agentdev would refuse them under a strong
runtime.

## Review Focus

1. **Sink bypass under a user-space network stack.** runsc's default netstack may route packets without consulting the host-kernel `local default dev lo` route the sink relies on, so a direct-IP connection could go unlogged or succeed. Task 4, Step 6 checks this explicitly, separately from Tier B.
2. **Ownership through virtiofs / the gVisor gofer.** keep-id is applied by podman, but file creation goes through a different layer under each runtime. Task 4, Step 4 checks three mount kinds, not just the workspace.
3. **Signal handling.** Ctrl-C and SIGTERM to `agentdev` must still stop the container and remove sidecars and networks (commit 0831096). Tier B covers this; confirm it actually ran and was not skipped.
4. **Interactive TTY.** `-i -t` with readline-heavy tools (claude's TUI). Task 4, Step 8 is a manual check.
5. **Leftovers after a failed start.** A runtime that fails mid-start must not leave containers, networks, or `/run/user/<uid>` state. Task 4, Step 9 checks `podman ps -a` and `podman network ls` after a forced failure.

---

### Task 1: Agent-only runtime hook on the spike branch

**Files:**
- Modify: `agentdev` (the `PODMAN_ARGS` assembly near line 228, and the `--dry-run` printout near line 258)
- Modify: `tests/smoke.sh` (two new checks)

**Interfaces:**
- Produces: environment variable `AGENTDEV_RUNTIME` (path or name of an OCI runtime). When set and non-empty, the agent container gets `--runtime "$AGENTDEV_RUNTIME"`. Environment variable `AGENTDEV_RUNTIME_FLAGS` (space-separated), each word becomes `--runtime-flag <word>`. The dry run prints `runtime:       <value>` (or `runtime:       (podman default)`).
- Sidecars in `lib/net.sh` are **not** changed.

- [ ] **Step 1: Create the branch**

```bash
git -C ~/h/src/agentdev switch -c spike/runtime-isolation
```

- [ ] **Step 2: Write the failing smoke checks** in `tests/smoke.sh`, using the file's `check` helper and an existing dry-run config:

```bash
check "AGENTDEV_RUNTIME shown in dry run" \
  'AGENTDEV_RUNTIME=runsc "$AD" -c "$TMP/a.json" --dry-run 2>&1 | grep -q "^runtime: *runsc$"'
check "no AGENTDEV_RUNTIME -> podman default" \
  '"$AD" -c "$TMP/a.json" --dry-run 2>&1 | grep -q "^runtime: *(podman default)$"'
```

- [ ] **Step 3: Run and confirm both fail**

Run: `make test`
Expected: the two new checks FAIL; everything else passes.

- [ ] **Step 4: Implement** a `RUNTIME_ARGS` array in `agentdev`, built from the two variables, placed in `PODMAN_ARGS` after `NET_ARGS`, plus the dry-run line. Reject `AGENTDEV_RUNTIME_FLAGS` set without `AGENTDEV_RUNTIME` with an error and exit 1 (no silent ignore).

- [ ] **Step 5: Run and confirm pass**

Run: `make test`
Expected: all checks pass.

- [ ] **Step 6: Commit**

```bash
git -C ~/h/src/agentdev add agentdev tests/smoke.sh
git -C ~/h/src/agentdev commit -m "spike: AGENTDEV_RUNTIME selects the agent container's OCI runtime"
```

### Task 2: Install runsc and get one container running rootless

**Files:**
- Create: `docs/runtime-isolation.md` (findings doc; this task writes its runsc install section)

- [ ] **Step 1: Operator installs runsc.** Agent prints the install steps from https://gvisor.dev/docs/user_guide/install/ (fetch the page; do not write them from memory) and waits. Do **not** run `runsc install` (that writes Docker's `daemon.json`); podman takes the path directly.

- [ ] **Step 2: Smallest rootless run**

Run: `podman run --rm --runtime /usr/bin/runsc docker.io/library/alpine dmesg`
Expected: gVisor boot lines ("Starting gVisor..."). If it fails, record the exact error.

- [ ] **Step 3: If Step 2 fails, find the minimum fix.** Try in this order, one at a time, recording each result: `--runtime-flag ignore-cgroups`; `--runtime-flag network=host`; an AppArmor profile for `/usr/bin/runsc` permitting `userns` (operator installs it). Do not turn off `apparmor_restrict_unprivileged_userns` system-wide; if that is the only fix, record it as a D11 FAIL.

- [ ] **Step 4: Run the agent image**

Run: `AGENTDEV_RUNTIME=/usr/bin/runsc AGENTDEV_RUNTIME_FLAGS="<flags from Step 3>" agentdev -c <a config with network.mode off> -- bash -lc 'id; dmesg | head -3; claude --version'`
Expected: `id -u` equals host uid; gVisor `dmesg`; claude prints a version.

- [ ] **Step 5: Record** the commands, flags, and output in `docs/runtime-isolation.md` under `## runsc: install`. Commit.

### Task 3: Build crun with libkrun and get one container running rootless

**Files:**
- Modify: `docs/runtime-isolation.md` (`## krun: install`)

- [ ] **Step 1: Pick the build source.** Fetch the current build instructions from the libkrun repo (https://github.com/containers/libkrun) and crun's `--with-libkrun` docs (https://github.com/containers/crun). Record the versions used. Everything installs under `/usr/local` so the distro crun stays the default.

- [ ] **Step 2: Operator builds and installs** libkrunfw, libkrun, and crun with libkrun. Agent prints the commands and waits.

- [ ] **Step 3: Confirm the feature**

Run: `/usr/local/bin/crun --version`
Expected: feature list includes `+LIBKRUN`.

- [ ] **Step 4: Smallest rootless run.** crun becomes krun when invoked under the name `krun`; create that symlink (`/usr/local/bin/krun -> crun`), per the crun docs.

Run: `podman run --rm --runtime /usr/local/bin/krun docker.io/library/alpine uname -r`
Expected: a kernel version other than `6.17.0-1033-oem`.

- [ ] **Step 5: Set VM size.** Find from the crun/libkrun docs how vCPUs and memory are set (annotation names), and set them to match what a crun container gets in practice for builds (record the values). Re-run Step 4 with them.

- [ ] **Step 6: Run the agent image** as in Task 2 Step 4 with `AGENTDEV_RUNTIME=/usr/local/bin/krun`. Expected: host uid, non-host kernel, claude version.

- [ ] **Step 7: Record** in `docs/runtime-isolation.md`, including the total install effort (packages, build steps). Commit.

### Task 4: Conformance under each runtime

Run every step once for crun (baseline, `AGENTDEV_RUNTIME` unset), once for runsc, once for krun.
A runtime that failed Task 2 or 3 is recorded as NO-GO here and skipped (record the skip; this is
not stubbing a test).

**Files:**
- Modify: `docs/runtime-isolation.md` (`## Conformance`, one results table, columns crun / runsc / krun, rows D1-D9 plus devices)

- [ ] **Step 1: D1.** While a container runs, `ps -o user,cmd -C runsc-sandbox,runsc-gofer,krun,crun` (adjust names to what is seen). Record which processes run and as which user.

- [ ] **Step 2: D2.** runsc: `dmesg | head -3`. krun: `uname -r`.

- [ ] **Step 3: D3.** `agentdev -- bash -lc 'id; ls -l "$HOST_HOME"; ls /etc/ssl/certs | wc -l; sudo -n true && echo sudo-ok'`. Expected: host uid, symlink to `/home/developer`, non-zero cert count, `sudo-ok`.

- [ ] **Step 4: D4.** Config with a workspace, `mounts.agent_folder`, and one `mounts.read_write` folder. Inside: `touch` a file in each. On host: `stat -c '%u:%g' <each>` equals `$(id -u):$(id -g)`.

- [ ] **Step 5: D5.** `workspace.mode: "ro"` plus skills and MCP config. Inside: `touch` in each; expected `Read-only file system` for all three.

- [ ] **Step 6: D6/D7 direct checks (Review Focus 1).** With `network.mode: allowlist`, `network.allow: ["api.anthropic.com"]`, `network.log: true`:
  - `curl -sS -o /dev/null -w '%{http_code}' https://api.anthropic.com` returns an HTTP status (any) through the proxy.
  - `curl -sS https://example.com` is refused; the egress log has a deny line for `example.com`.
  - `curl -sS --noproxy '*' --connect-timeout 5 https://1.1.1.1` fails; the egress log has a sink line for `1.1.1.1`.
  - `getent hosts unique-<random>.example` fails; the egress log has a DNS line for that name.
  Repeat with `network.mode: none` + `network.log: true` for the last two.
  For runsc, if the bypass line is missing or the connection succeeds, re-run with `AGENTDEV_RUNTIME_FLAGS="network=host"` and record both results.

- [ ] **Step 7: D8.** `AGENTDEV_RUNTIME=<rt> AGENTDEV_RUNTIME_FLAGS=<flags> make test-live`. Record pass/fail/skip counts and every FAIL's output. Confirm the signal-handling case ran (Review Focus 3).

- [ ] **Step 8: Interactive (Review Focus 4).** `agentdev` with no one-shot; start `claude`, type, resize the terminal, Ctrl-C, exit. Record anything broken.

- [ ] **Step 9: Failed-start cleanup (Review Focus 5).** `AGENTDEV_RUNTIME=/nonexistent agentdev -c <allowlist config> -- true`; then `podman ps -a --filter label=agentdev.net` and `podman network ls` show nothing new.

- [ ] **Step 10: Devices.** With `workspace.usb: true` and one `mounts.tty_devices` entry (e.g. `/dev/ttyUSB0` if present; otherwise record as not testable), record what happens.

- [ ] **Step 11: D9.** For each runtime that passed Steps 1-7: `AGENTDEV_RUNTIME=<rt> make test-live-containment`. Record the trust report (HELD/BREACHED/skip). This costs real model usage; run it once per runtime.

- [ ] **Step 12: Commit** the filled table.

### Task 5: Benchmarks

**Files:**
- Create: `scripts/bench-runtime.sh` (spike branch only)
- Modify: `docs/runtime-isolation.md` (`## Performance`)

**Interfaces:**
- Consumes: `AGENTDEV_RUNTIME`, `AGENTDEV_RUNTIME_FLAGS` from Task 1.
- Produces: `scripts/bench-runtime.sh <config> <runs>` prints one line per benchmark: `name median_seconds min_seconds max_seconds`.

Benchmarks (each run in a fresh container, 5 runs, median reported, `network.mode: none`):

| Name | Command inside the container | Measures |
|---|---|---|
| `start` | `true` | cold start to exit |
| `files` | Python: create, stat, read, delete 50,000 small files in the workspace | metadata-heavy I/O through the mount |
| `cargo` | `cargo new` then `cargo build --release` of a generated crate with 200 modules, no dependencies (offline) | compile: syscalls, many small files, CPU |
| `self-test` | `make test` on a copy of the agentdev checkout in the workspace | many short processes (bash, python) |

- [ ] **Step 1: Write `scripts/bench-runtime.sh`.** Timing with `date +%s.%N` around each `agentdev` invocation; generated inputs created on the host before timing starts so creation is not measured.

- [ ] **Step 2: Sanity run** with crun and `runs=1`. Expected: four lines, all commands exit 0.

- [ ] **Step 3: Full runs** for crun, runsc, krun (and runsc `network=host` if Task 4 Step 6 needed it). Record the table and each runtime's ratio to crun.

- [ ] **Step 4: Commit.**

### Task 6: Findings and recommendation

**Files:**
- Modify: `docs/runtime-isolation.md` (`## Verdict`, at the top)

- [ ] **Step 1: Fill the Decision Criteria table** (D1-D11) per runtime with PASS/FAIL and a one-line reason each.

- [ ] **Step 2: Verdict per runtime:** GO / GO-WITH-CHANGES (list the changes) / NO-GO.

- [ ] **Step 3: If any runtime is GO or GO-WITH-CHANGES**, add `## Proposed follow-up`: the config key it would become, what agentdev must refuse with it (devices), doc changes (prerequisites, VISION section 5), and which test tier gains a runtime matrix. This is input to a design, not the design.

- [ ] **Step 4: If both are NO-GO**, say which assumption failed, and whether rootful Docker + runsc (which gives up N2) or a microVM-per-run design is worth a separate spike.

- [ ] **Step 5: Commit** and hand `docs/runtime-isolation.md` to the operator for the decision.
