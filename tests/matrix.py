#!/usr/bin/env python3
"""Offline permutation tests for the agentdev config schema (Tier A of the testing
plan). Each case writes one config and runs `agentdev -c <file> --dry-run` in a
throwaway HOME + workspace, asserting invariants on the settled plan. No container,
no network, no real credentials.

Groups:
  G1  interactive vs one-shot
  G2  workspace (mount, mode, ssh/usb, files)
  G3  mounts (agent_folder, read_only/read_write, history/memory, tty_devices)
  G4  network (off / none / allowlist)
  G5  negatives (fail closed)
  G6  skills
  G7  mcp
  G8  host_login (stage the host claude login; never mount the live file)
  G9  secure defaults (network.mode required, ssh/usb off, hardened privileges,
      protected host paths, git lock, host-run review)

Run directly or via `make test`. Exit status is non-zero if any case fails.
"""
import json
import os
import subprocess
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGENTDEV = os.path.join(REPO, "agentdev")
PASS = 0
FAIL = 0


def make_fixtures(root):
    home = os.path.join(root, "home")
    ws = os.path.join(root, "ws")
    for name in ("home", "ws", "ref", "out", "ahome", "hist", "mem"):
        os.makedirs(os.path.join(root, name), exist_ok=True)
    with open(os.path.join(root, "task.md"), "w") as fh:   # prompt at the config dir
        fh.write("do the thing\n")
    with open(os.path.join(root, "secret.env"), "w") as fh:
        fh.write("ANTHROPIC_API_KEY=x\n")
    return home, ws


def run(config, root, home, extra_env=None, dry=True, path=None):
    path = path or os.path.join(root, "case.json")
    with open(path, "w") as fh:
        json.dump(config, fh)
    env = dict(os.environ)
    env["HOME"] = home
    env.pop("AGENTDEV_CONFIG", None)
    env.pop("XDG_CONFIG_HOME", None)   # hermetic: skills profiles resolve under $HOME/.config
    env.pop("XDG_DATA_HOME", None)
    env.pop("CLAUDE_CONFIG_DIR", None)   # hermetic: host_login resolves under $HOME/.claude
    env.update(extra_env or {})
    argv = [AGENTDEV, "-c", path] + (["--dry-run"] if dry else [])
    proc = subprocess.run(argv, cwd=root, env=env, capture_output=True, text=True)
    return proc.returncode, proc.stdout + proc.stderr


def check(desc, cond, out=""):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print(f"  FAIL  {desc}")
        for ln in out.splitlines():
            print(f"        | {ln}")


def line(out, key):
    for ln in out.splitlines():
        if ln.strip().startswith(key):
            return ln
    return ""


def podman_line(out):
    return line(out, "podman run")


def positive(desc, cfg, root, home, checks, extra_env=None):
    rc, out = run(cfg, root, home, extra_env)
    ok = rc == 0
    check(f"{desc}: exits 0", ok, "" if ok else out)
    if not ok:
        return
    for sub, pred in checks:
        r = pred(out)
        check(f"{desc}: {sub}", r, out if not r else "")


def negative(desc, cfg, root, home, must, extra_env=None):
    rc, out = run(cfg, root, home, extra_env)
    ok = rc != 0 and must in out
    check(f"{desc}: fails ('{must}')", ok, out if not ok else "")


def main():
    root = tempfile.mkdtemp(prefix="agentdev-matrix.")
    try:
        home, ws = make_fixtures(root)
        P = lambda *a: os.path.join(root, *a)
        NET_OFF = {"network": {"mode": "off"}}
        base = {"workspace": {"source": ws, "mount": "work"}, **NET_OFF}

        print("G1  interactive vs one-shot")
        positive("interactive default", dict(base), root, home, [
            ("run mode interactive", lambda o: "run mode:      interactive" in o),
            ("command ends in bash", lambda o: podman_line(o).rstrip().endswith(" bash")),
            ("no prompt mount", lambda o: "/.agentdev-prompt" not in o),
        ])
        for agent, model in (("claude", "claude-opus-5-5"), ("omp", ""), ("pi", "")):
            cfg = {**base, "one-shot": {"agent": agent, "prompt": "task.md"}}
            if model:
                cfg["one-shot"]["model"] = model
            want_env = agent == "claude" and bool(model)
            positive(f"one-shot/{agent}", cfg, root, home, [
                ("run mode one-shot", lambda o: "run mode:      one-shot" in o),
                (f"agent {agent}", lambda o, a=agent: f"agent:         {a}" in o),
                ("prompt mounted ro", lambda o: "/.agentdev-prompt:ro" in o),
                # the bash -lc command is %q-escaped in the plan, so spaces print as "\ ".
                (f"headless {agent} built", lambda o, a=agent: (a + "\\ ") in podman_line(o)),
                ("model env", lambda o, w=want_env: ("ANTHROPIC_MODEL=" in o) == w),
            ])

        print("G2  workspace")
        positive("mount name -> /name and workdir", {"workspace": {"source": ws, "mount": "proj"}, **NET_OFF},
                 root, home, [
            ("mounts at /proj", lambda o: ":/proj:rw" in podman_line(o)),
            ("-w /proj", lambda o: "-w /proj" in podman_line(o)),
            ("enc -proj", lambda o: "enc: -proj" in o),
        ])
        positive("mount defaults to basename", {"workspace": {"source": ws}, **NET_OFF}, root, home, [
            ("mounts at /ws", lambda o: ":/ws:rw" in podman_line(o)),
        ])
        positive("mode ro", {"workspace": {"source": ws, "mount": "work", "mode": "ro"}, **NET_OFF}, root, home, [
            ("workspace ro", lambda o: ":/work:ro" in podman_line(o)),
        ])
        positive("ssh/usb off", {"workspace": {"source": ws, "mount": "work", "ssh": False, "usb": False}, **NET_OFF},
                 root, home, [
            ("no .ssh mount", lambda o: "/.ssh:" not in podman_line(o)),
            ("no usb device", lambda o: "/dev/bus/usb" not in podman_line(o)),
        ])
        positive("workspace.files inject", {"workspace": {"source": ws, "mount": "work",
                 "files": [{"source": P("secret.env"), "name": ".env"}]}, **NET_OFF}, root, home, [
            ("file bound ro into /work", lambda o: ":/work/.env:ro" in podman_line(o)),
        ])

        print("G3  mounts")
        positive("agent_folder home mounts", {**base, "mounts": {"agent_folder": P("ahome")}},
                 root, home, [
            ("home shown", lambda o: f"agent home:    {P('ahome')}" in o),
            (".claude mounted", lambda o: ":/home/developer/.claude:rw" in podman_line(o)),
            (".claude.json mounted", lambda o: ":/home/developer/.claude.json:rw" in podman_line(o)),
            ("--name + home label", lambda o: "--name agentdev-" in podman_line(o) and "agentdev.home=" in podman_line(o)),
        ])
        positive("ephemeral home when omitted", dict(base), root, home, [
            ("ephemeral", lambda o: "ephemeral" in line(o, "agent home:")),
            ("no home mount", lambda o: ":/home/developer/.claude:" not in podman_line(o)),
        ])
        positive("read_only/read_write pairs", {**base, "mounts": {
                 "read_only": [{"src": P("ref"), "dest": "/ref"}],
                 "read_write": [{"src": P("out"), "dest": "/out"}]}}, root, home, [
            ("ref ro", lambda o: f"{P('ref')}:/ref:ro" in podman_line(o)),
            ("out rw", lambda o: f"{P('out')}:/out:rw" in podman_line(o)),
        ])
        positive("claude history+memory redirect", {**base, "mounts": {
                 "history": P("hist"), "memory": P("mem")}}, root, home, [
            ("history to projects/-work", lambda o: f"{P('hist')}:/home/developer/.claude/projects/-work:rw" in podman_line(o)),
            ("memory to .../memory", lambda o: f"{P('mem')}:/home/developer/.claude/projects/-work/memory:rw" in podman_line(o)),
        ])
        positive("omp memory redirect", {**base, "mounts": {"memory": P("mem")},
                 "one-shot": {"agent": "omp", "prompt": "task.md"}}, root, home, [
            ("memory to omp memories", lambda o: f"{P('mem')}:/home/developer/.omp/agent/memories:rw" in podman_line(o)),
        ])
        import glob
        ttys = [d for d in glob.glob("/dev/tty[0-9]") + glob.glob("/dev/ttyS[0-9]")
                if os.path.exists(d)]
        if ttys:
            dev = ttys[0]
            positive("tty_devices", {**base, "mounts": {"tty_devices": [dev]}}, root, home, [
                ("device passed", lambda o, d=dev: f"--device {d}" in podman_line(o)),
            ])
        else:
            print("  skip  tty_devices (no /dev/ttyN device on this host)")

        print("G4  network")
        positive("off", dict(base), root, home, [
            ("network off", lambda o: "network:       off" in o),
            ("no proxy", lambda o: "HTTPS_PROXY" not in o),
            ("no sink", lambda o: "container:agentdev-sink-" not in podman_line(o)),
            ("no ssh proxy config", lambda o: "agentdev-proxy.conf" not in podman_line(o)),
        ])
        positive("none", {**base, "network": {"mode": "none"}}, root, home, [
            ("--network none", lambda o: "--network none" in podman_line(o)),
            ("no sink without log", lambda o: "agentdev-sink-" not in podman_line(o)),
        ])
        positive("none + log", {**base, "network": {"mode": "none", "log": True}}, root, home, [
            ("joins the sink's namespace", lambda o: "--network container:agentdev-sink-" in podman_line(o)),
            ("not --network none", lambda o: "--network none" not in podman_line(o)),
            ("resolv.conf points at the sink", lambda o: "/etc/resolv.conf:ro" in podman_line(o)),
            ("hosts file names the agent's host", lambda o: "/etc/hosts:ro" in podman_line(o)
                                                        and "--hostname agentdev" in podman_line(o)),
            ("no proxy", lambda o: "HTTPS_PROXY" not in podman_line(o)),
            ("no ssh proxy config", lambda o: "agentdev-proxy.conf" not in podman_line(o)),
            ("plan names the sink", lambda o: "network:       none (sink: every attempt logged" in o),
        ])
        positive("allowlist", {**base, "network": {"mode": "allowlist", "allow": ["api.anthropic.com"], "log": True}},
                 root, home, [
            ("proxy env", lambda o: "HTTPS_PROXY=http://agentdev-proxy-" in podman_line(o)),
            ("joins the sink's namespace", lambda o: "--network container:agentdev-sink-" in podman_line(o)),
            ("not on the internal net directly", lambda o: "--network agentdev-int-" not in podman_line(o)),
            ("resolv.conf points at the sink", lambda o: "/etc/resolv.conf:ro" in podman_line(o)),
            ("hosts names the proxy", lambda o: "/etc/hosts:ro" in podman_line(o)),
            ("fixed hostname", lambda o: "--hostname agentdev" in podman_line(o)),
            ("allow printed", lambda o: "api.anthropic.com" in o),
            ("plan names the sink", lambda o: "via proxy sidecar and sink" in o),
            ("ssh sent through the proxy", lambda o:
                "/etc/ssh/ssh_config.d/agentdev-proxy.conf:ro" in podman_line(o)),
        ])
        positive("allowlist, no log", {**base, "network": {"mode": "allowlist", "allow": ["api.anthropic.com"]}},
                 root, home, [
            ("the sink still closes DNS", lambda o: "--network container:agentdev-sink-" in podman_line(o)),
        ])

        print("G5  negatives (fail closed)")
        negative("unknown key", {**base, "bogus": 1}, root, home, "bogus: unknown key")
        negative("retired profile", {**base, "profile": {"mode": "clean"}}, root, home,
                 "profile: removed")
        negative("retired auth", {**base, "auth": {"mode": "auto"}}, root, home, "auth: removed")
        negative("bad enum", {**base, "network": {"mode": "nope"}}, root, home, "must be one of")
        negative("read_only as map", {**base, "mounts": {"read_only": {"a": "/b"}}}, root, home,
                 "must be a list of { src, dest }")
        negative("tty not tty", {**base, "mounts": {"tty_devices": ["/dev/bus/usb"]}}, root, home,
                 "must be a /dev/ttyX")
        negative("pi + memory", {**base, "mounts": {"memory": P("mem")},
                 "one-shot": {"agent": "pi", "prompt": "task.md"}}, root, home,
                 "no separable memory folder")
        negative("omp + history", {**base, "mounts": {"history": P("hist")},
                 "one-shot": {"agent": "omp", "prompt": "task.md"}}, root, home,
                 "no separable history folder")
        negative("one-shot no prompt", {**base, "one-shot": {"agent": "claude"}}, root, home,
                 "needs a prompt")
        negative("mount name with slash", {"workspace": {"source": ws, "mount": "a/b"}, **NET_OFF}, root, home,
                 "single path segment")
        negative("system-path mount name", {"workspace": {"source": ws, "mount": "etc"}, **NET_OFF}, root, home,
                 "collides with a system path")
        negative("missing read_only source", {**base, "mounts": {"read_only": [{"src": P("nope"), "dest": "/x"}]}},
                 root, home, "not an existing directory")

        print("G6  skills")
        store = P("store")
        def mkskill(st, name, body=True):
            d = os.path.join(st, name)
            os.makedirs(d, exist_ok=True)
            if body:
                with open(os.path.join(d, "SKILL.md"), "w") as fh:
                    fh.write(f"---\nname: {name}\n---\nbody\n")
            return d
        mkskill(store, "git-ops")
        mkskill(store, "documentation")
        mkskill(store, "broken", body=False)   # a dir in the store with no SKILL.md
        def mkprofile(name, text):
            pdir = os.path.join(home, ".config", "agentdev", "profiles")
            os.makedirs(pdir, exist_ok=True)
            with open(os.path.join(pdir, name), "w") as fh:
                fh.write(text)

        def skline(o):
            return line(o, "skills:")

        positive("skills include", {**base, "skills": {"store": store, "include": ["git-ops", "documentation"]}},
                 root, home, [
            ("lists git-ops", lambda o: "git-ops" in skline(o)),
            ("lists documentation", lambda o: "documentation" in skline(o)),
        ])
        mkprofile("bundle", "git-ops\n")
        positive("skills dedup profile+include", {**base, "skills": {"store": store, "profile": "bundle",
                 "include": ["git-ops"]}}, root, home, [
            ("git-ops appears once", lambda o: skline(o).count("git-ops") == 1),
        ])
        mkprofile("withcomments", "# a comment\n\ngit-ops\n  # indented\n")
        positive("skills profile comments ignored", {**base, "skills": {"store": store, "profile": "withcomments"}},
                 root, home, [
            ("git-ops resolved", lambda o: "git-ops" in skline(o)),
            ("no comment text leaked", lambda o: "comment" not in skline(o) and "#" not in skline(o)),
        ])
        negative("skills unknown name", {**base, "skills": {"store": store, "include": ["nope"]}},
                 root, home, "nope")
        negative("skills missing profile", {**base, "skills": {"store": store, "profile": "ghost"}},
                 root, home, "ghost")
        negative("skills missing store", {**base, "skills": {"store": P("nostore"), "include": ["git-ops"]}},
                 root, home, "store")
        negative("skills non-conforming", {**base, "skills": {"store": store, "include": ["broken"]}},
                 root, home, "broken")
        # a requested name must be a valid skill name, not a path that traverses out of the store
        os.makedirs(P("evil"), exist_ok=True)   # sibling of the store: store/../evil
        with open(os.path.join(P("evil"), "SKILL.md"), "w") as fh:
            fh.write("---\nname: evil\n---\n")
        negative("skills name traversal", {**base, "skills": {"store": store, "include": ["../evil"]}},
                 root, home, "valid skill name")
        ah2 = P("ahome2")
        hp = os.path.join(ah2, ".claude", "skills", "git-ops")
        os.makedirs(hp, exist_ok=True)
        with open(os.path.join(hp, "SKILL.md"), "w") as fh:
            fh.write("---\nname: git-ops\n---\nhand-placed\n")
        positive("skills fold hand-placed wins", {**base, "skills": {"store": store, "include": ["git-ops"]},
                 "mounts": {"agent_folder": ah2}}, root, home, [
            ("git-ops appears once", lambda o: skline(o).count("git-ops") == 1),
            ("note hand-placed wins", lambda o: "hand-placed" in o.lower()),
        ])

        print("G7  mcp")
        def mkmcp(path, server="demo"):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as fh:
                json.dump({"mcpServers": {server: {"command": "true"}}}, fh)
            return path
        def mcpdest(name):
            return f"/home/developer/.agentdev-mcp/{name}"
        good = mkmcp(P("mcpcfg", "good.json"))
        osbase = {**base, "one-shot": {"agent": "claude", "prompt": "task.md"}}

        positive("mcp one-shot flags", {**osbase, "mcp": [good]}, root, home, [
            ("strict flag", lambda o: "--strict-mcp-config" in podman_line(o)),
            ("mcp-config flag", lambda o: "--mcp-config" in podman_line(o)),
            ("staged 00.json", lambda o: mcpdest("00.json") in podman_line(o)),
            ("plan line strict", lambda o: "strict" in line(o, "mcp:")),
            ("plan line shows basename", lambda o: "good.json" in line(o, "mcp:")),
        ])
        positive("mcp deny-all", {**osbase, "mcp": []}, root, home, [
            ("strict flag", lambda o: "--strict-mcp-config" in podman_line(o)),
            ("no --mcp-config", lambda o: "--mcp-config" not in podman_line(o)),
            ("plan deny-all", lambda o: "deny-all" in line(o, "mcp:")),
        ])
        positive("mcp absent", dict(osbase), root, home, [
            ("no strict flag", lambda o: "--strict-mcp-config" not in podman_line(o)),
            ("no AGENTDEV_MCP_ARGS", lambda o: "AGENTDEV_MCP_ARGS" not in o),
        ])
        a = mkmcp(P("mcpcfg", "a.json"))
        b = mkmcp(P("mcpcfg", "b.json"))
        positive("mcp multiple + order", {**osbase, "mcp": [a, b]}, root, home, [
            ("00 and 01 ordered", lambda o: mcpdest("00.json") in podman_line(o)
                and mcpdest("01.json") in podman_line(o)
                and podman_line(o).index("00.json") < podman_line(o).index("01.json")),
        ])
        c1 = mkmcp(P("d1", "s.json"))
        c2 = mkmcp(P("d2", "s.json"))
        positive("mcp same-basename files", {**osbase, "mcp": [c1, c2]}, root, home, [
            ("00.json present", lambda o: mcpdest("00.json") in podman_line(o)),
            ("01.json present (distinct)", lambda o: mcpdest("01.json") in podman_line(o)),
        ])
        # a crafted or spaced basename must not reach the headless command (no injection,
        # no arg-split): staged files are named by index only, no operator text.
        eviln = mkmcp(P("evildir", "a;touch_PWNED.json"))
        positive("mcp hostile basename neutralized", {**osbase, "mcp": [eviln]}, root, home, [
            ("staged as index name", lambda o: mcpdest("00.json") in podman_line(o)),
            ("basename not in command", lambda o: "touch_PWNED" not in podman_line(o) and "a;touch" not in podman_line(o)),
        ])
        spacen = mkmcp(P("spacedir", "my servers.json"))
        positive("mcp spaced basename neutralized", {**osbase, "mcp": [spacen]}, root, home, [
            ("staged as index name", lambda o: mcpdest("00.json") in podman_line(o)),
            ("no split basename", lambda o: "00-my" not in podman_line(o) and "my servers" not in podman_line(o)),
        ])
        positive("mcp interactive env", {**base, "mcp": [good]}, root, home, [
            ("AGENTDEV_MCP_ARGS set", lambda o: "AGENTDEV_MCP_ARGS=" in podman_line(o)),
            ("strict in env", lambda o: "--strict-mcp-config" in podman_line(o)),
            ("command ends in bash", lambda o: podman_line(o).rstrip().endswith(" bash")),
        ])
        negative("mcp rejects non-claude", {**base, "one-shot": {"agent": "omp", "prompt": "task.md"},
                 "mcp": [good]}, root, home, "claude agent")
        negative("mcp missing file", {**osbase, "mcp": [P("nope.json")]}, root, home,
                 "not an existing readable file")

        print("G8  host_login")
        def mklogin(cfgdir):
            os.makedirs(cfgdir, exist_ok=True)
            path = os.path.join(cfgdir, ".credentials.json")
            with open(path, "w") as fh:
                json.dump({"claudeAiOauth": {"accessToken": "FAKE-SECRET-TOKEN"}}, fh)
            return path
        login = mklogin(os.path.join(home, ".claude"))
        positive("host_login interactive", {**base, "host_login": True}, root, home, [
            ("plan line", lambda o: "host claude login" in line(o, "credentials:")),
            ("source path in plan", lambda o: login in line(o, "credentials:")),
            # only a per-run copy is ever mounted, never the live file
            ("live source never mounted", lambda o: login not in podman_line(o)),
            ("token never printed", lambda o: "FAKE-SECRET-TOKEN" not in o),
        ])
        positive("host_login one-shot claude", {**osbase, "host_login": True}, root, home, [
            ("plan line", lambda o: "host claude login" in line(o, "credentials:")),
        ])
        positive("host_login false", {**base, "host_login": False}, root, home, [
            ("no host login", lambda o: "host claude login" not in o),
            ("workspace credentials", lambda o: ".env/.envrc" in line(o, "credentials:")),
        ])
        positive("host_login absent", dict(base), root, home, [
            ("no host login", lambda o: "host claude login" not in o),
        ])
        alt = mklogin(P("altcfg"))
        positive("host_login honors CLAUDE_CONFIG_DIR", {**base, "host_login": True}, root, home, [
            ("alt source in plan", lambda o: alt in line(o, "credentials:")),
        ], extra_env={"CLAUDE_CONFIG_DIR": P("altcfg")})
        os.makedirs(P("nologin"), exist_ok=True)
        negative("host_login missing login", {**base, "host_login": True}, root, home,
                 "no claude login found", extra_env={"CLAUDE_CONFIG_DIR": P("nologin")})
        negative("host_login rejects non-claude", {**base, "host_login": True,
                 "one-shot": {"agent": "omp", "prompt": "task.md"}}, root, home,
                 "host_login requires the claude agent")
        # A real (non-dry) launch that fails at the login check, after skills and mcp have
        # staged their copies: the failure exits before podman, and must leave nothing in
        # TMPDIR (mcp configs can carry API keys in their env fields).
        os.makedirs(P("leaktmp"), exist_ok=True)
        rc, out = run({**base, "host_login": True, "mcp": [good]}, root, home, dry=False,
                      extra_env={"CLAUDE_CONFIG_DIR": P("nologin"), "TMPDIR": P("leaktmp")})
        check("host_login missing login (real run): fails",
              rc != 0 and "no claude login found" in out, out)
        check("host_login missing login (real run): no staging left in TMPDIR",
              os.listdir(P("leaktmp")) == [], "left: " + " ".join(os.listdir(P("leaktmp"))))

        print("G9  secure defaults")
        ws_only = {"workspace": {"source": ws, "mount": "work"}}
        negative("network.mode required", dict(ws_only), root, home, "network.mode is required")
        negative("network.mode required (block without mode)",
                 {**ws_only, "network": {"allow": ["api.anthropic.com"]}}, root, home,
                 "network.mode is required")

        # A fake host ssh setup: a private key, known_hosts, and a live agent socket.
        import socket
        host_ssh = os.path.join(home, ".ssh")
        os.makedirs(host_ssh, exist_ok=True)
        with open(os.path.join(host_ssh, "id_ed25519"), "w") as fh:
            fh.write("FAKE-PRIVATE-KEY\n")
        with open(os.path.join(host_ssh, "known_hosts"), "w") as fh:
            fh.write("github.com ssh-ed25519 AAAA\n")
        agent_sock_path = P("agent.sock")
        agent_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        agent_sock.bind(agent_sock_path)
        ssh_env = {"SSH_AUTH_SOCK": agent_sock_path}
        positive("ssh off by default", dict(base), root, home, [
            ("no agent socket", lambda o: "/ssh-agent" not in podman_line(o)),
            ("no .ssh mount", lambda o: "/home/developer/.ssh" not in podman_line(o)),
            ("plan ssh=false", lambda o: "workspace:     ssh=false " in o),
        ], extra_env=ssh_env)
        positive("usb off by default", dict(base), root, home, [
            ("no usb device", lambda o: "/dev/bus/usb" not in podman_line(o)),
            ("plan usb=false", lambda o: "usb=false" in line(o, "workspace:     ssh=")),
        ])
        ssh_on = {"workspace": {"source": ws, "mount": "work", "ssh": True}, **NET_OFF}
        positive("ssh on: socket + known_hosts only", ssh_on, root, home, [
            ("agent socket forwarded", lambda o: f"{agent_sock_path}:/ssh-agent" in podman_line(o)),
            ("known_hosts ro", lambda o: f"{host_ssh}/known_hosts:/home/developer/.ssh/known_hosts:ro" in podman_line(o)),
            ("~/.ssh dir never mounted", lambda o: f"{host_ssh}:" not in podman_line(o)),
            ("private key never mounted", lambda o: "id_ed25519" not in podman_line(o)),
        ], extra_env=ssh_env)
        os.remove(os.path.join(host_ssh, "known_hosts"))
        positive("ssh on, no known_hosts", ssh_on, root, home, [
            ("agent socket forwarded", lambda o: "/ssh-agent" in podman_line(o)),
            ("no known_hosts mount", lambda o: "known_hosts" not in podman_line(o)),
        ], extra_env=ssh_env)
        agent_sock.close()

        positive("hardened by default", dict(base), root, home, [
            ("starts as container root for the entrypoint", lambda o: "--user 0" in podman_line(o)),
            ("no-new-privileges", lambda o: "--security-opt no-new-privileges" in podman_line(o)),
            ("all caps dropped", lambda o: "--cap-drop all" in podman_line(o)),
            ("entrypoint caps only", lambda o: all(f"--cap-add {c}" in podman_line(o)
                for c in ("CHOWN", "DAC_OVERRIDE", "FOWNER", "SETUID", "SETGID"))),
            ("no other caps", lambda o: podman_line(o).count("--cap-add ") == 5),
            ("sudo not enabled", lambda o: "AGENTDEV_SUDO" not in podman_line(o)),
            ("plan says hardened", lambda o: "hardened" in line(o, "privileges:")),
        ])
        positive("sudo opt-in", {**base, "sudo": True}, root, home, [
            ("starts as container root", lambda o: "--user 0" in podman_line(o)),
            ("sudo enabled for the entrypoint", lambda o: "AGENTDEV_SUDO=1" in podman_line(o)),
            ("no no-new-privileges", lambda o: "no-new-privileges" not in podman_line(o)),
            ("no cap drop", lambda o: "--cap-drop" not in podman_line(o)),
            ("plan says sudo", lambda o: "sudo" in line(o, "privileges:")),
        ])
        positive("sudo false is hardened", {**base, "sudo": False}, root, home, [
            ("no-new-privileges", lambda o: "--security-opt no-new-privileges" in podman_line(o)),
        ])
        negative("sudo must be a bool", {**base, "sudo": "yes"}, root, home, "sudo: must be true or false")

        # Protected host paths: never bind-mounted, whether named directly, from inside, or
        # by mounting a folder that contains them.
        host_claude = os.path.join(home, ".claude")
        os.makedirs(os.path.join(host_claude, "projects", "x"), exist_ok=True)
        with open(os.path.join(home, ".claude.json"), "w") as fh:
            fh.write("{}\n")
        os.makedirs(os.path.join(home, ".sshx"), exist_ok=True)
        with open(os.path.join(host_ssh, "prompt.md"), "w") as fh:
            fh.write("do it\n")
        PROT = "exposes a protected host path"
        negative("protected: workspace is $HOME", {**NET_OFF, "workspace": {"source": home, "mount": "work"}},
                 root, home, PROT)
        negative("protected: read_only ~/.ssh", {**base, "mounts": {"read_only": [{"src": host_ssh, "dest": "/k"}]}},
                 root, home, PROT)
        negative("protected: read_write inside ~/.claude", {**base, "mounts": {"read_write": [
                 {"src": os.path.join(host_claude, "projects"), "dest": "/p"}]}}, root, home, PROT)
        negative("protected: read_only ancestor of $HOME", {**base, "mounts": {"read_only": [{"src": root, "dest": "/r"}]}},
                 root, home, PROT)
        negative("protected: agent_folder is $HOME", {**base, "mounts": {"agent_folder": home}}, root, home, PROT)
        negative("protected: history inside ~/.claude", {**base, "mounts": {
                 "history": os.path.join(host_claude, "projects", "x")}}, root, home, PROT)
        negative("protected: workspace.files private key", {**NET_OFF, "workspace": {"source": ws, "mount": "work",
                 "files": [{"source": os.path.join(host_ssh, "id_ed25519"), "name": "k"}]}}, root, home, PROT)
        negative("protected: workspace.files ~/.claude.json", {**NET_OFF, "workspace": {"source": ws, "mount": "work",
                 "files": [{"source": os.path.join(home, ".claude.json"), "name": "c.json"}]}}, root, home, PROT)
        negative("protected: prompt inside ~/.ssh", {**base, "one-shot": {"agent": "claude",
                 "prompt": os.path.join(host_ssh, "prompt.md")}}, root, home, PROT)
        negative("protected: CLAUDE_CONFIG_DIR", {**base, "mounts": {"read_only": [{"src": P("altcfg"), "dest": "/a"}]}},
                 root, home, PROT, extra_env={"CLAUDE_CONFIG_DIR": P("altcfg")})
        os.symlink(host_ssh, P("ssh-link"))
        negative("protected: symlink to ~/.ssh", {**base, "mounts": {"read_only": [{"src": P("ssh-link"), "dest": "/k"}]}},
                 root, home, PROT)
        positive("not protected: sibling name ~/.sshx", {**base, "mounts": {"read_only": [
                 {"src": os.path.join(home, ".sshx"), "dest": "/x"}]}}, root, home, [
            ("mounted", lambda o: f"{home}/.sshx:/x:ro" in podman_line(o)),
        ])

        # Git lock: every git dir under a writable mount gets read-only hooks and config.
        def mkgitdir(gd, hooks=True, worktree_config=False):
            os.makedirs(gd, exist_ok=True)
            if hooks:
                os.makedirs(os.path.join(gd, "hooks"), exist_ok=True)
            for name in ("config", "HEAD") + (("config.worktree",) if worktree_config else ()):
                with open(os.path.join(gd, name), "w") as fh:
                    fh.write("x\n")
        gws = P("gitws")
        mkgitdir(os.path.join(gws, ".git"), worktree_config=True)
        mkgitdir(os.path.join(gws, "sub", ".git"))
        mkgitdir(os.path.join(gws, ".git", "modules", "m"))
        mkgitdir(os.path.join(gws, "nohooks", ".git"), hooks=False)
        os.makedirs(os.path.join(gws, "wt"), exist_ok=True)
        with open(os.path.join(gws, "wt", ".git"), "w") as fh:
            fh.write("gitdir: /elsewhere/.git/worktrees/wt\n")
        gbase = {"workspace": {"source": gws, "mount": "work"}, **NET_OFF}
        def ro(host_rel, cont_rel):
            return f"{gws}/{host_rel}:/work/{cont_rel}:ro"
        positive("git lock on a rw workspace", gbase, root, home, [
            ("hooks ro", lambda o: ro(".git/hooks", ".git/hooks") in podman_line(o)),
            ("config ro", lambda o: ro(".git/config", ".git/config") in podman_line(o)),
            ("config.worktree ro", lambda o: ro(".git/config.worktree", ".git/config.worktree") in podman_line(o)),
            ("nested repo hooks ro", lambda o: ro("sub/.git/hooks", "sub/.git/hooks") in podman_line(o)),
            ("nested repo config ro", lambda o: ro("sub/.git/config", "sub/.git/config") in podman_line(o)),
            ("submodule hooks ro", lambda o: ro(".git/modules/m/hooks", ".git/modules/m/hooks") in podman_line(o)),
            ("submodule config ro", lambda o: ro(".git/modules/m/config", ".git/modules/m/config") in podman_line(o)),
            ("missing hooks dir still locked", lambda o: ro("nohooks/.git/hooks", "nohooks/.git/hooks") in podman_line(o)),
            ("gitdir file noted, not mounted", lambda o: "wt/.git" in o and ro("wt/.git", "wt/.git") not in podman_line(o)),
            ("plan line counts git dirs", lambda o: "4 git dir(s)" in line(o, "git lock:")),
        ])
        positive("no git lock on a ro workspace", {**gbase, "workspace": {"source": gws, "mount": "work", "mode": "ro"}},
                 root, home, [
            ("no hooks mount", lambda o: "/.git/hooks:" not in podman_line(o)),
            ("plan says none", lambda o: "none" in line(o, "git lock:")),
        ])
        positive("git lock on a read_write mount", {**base, "mounts": {"read_write": [{"src": gws, "dest": "/out"}]}},
                 root, home, [
            ("hooks ro at the dest", lambda o: f"{gws}/.git/hooks:/out/.git/hooks:ro" in podman_line(o)),
            ("config ro at the dest", lambda o: f"{gws}/.git/config:/out/.git/config:ro" in podman_line(o)),
        ])
        # Config lock: a config under a writable mount is bound read-only over itself.
        def cfg_at(desc, cfg, path, checks=None, must=None):
            rc, out = run(cfg, root, home, path=path)
            if must:
                ok = rc != 0 and must in out
                check(f"{desc}: fails ('{must}')", ok, out if not ok else "")
                return
            check(f"{desc}: exits 0", rc == 0, out if rc else "")
            for sub, pred in (checks or []) if rc == 0 else []:
                r = pred(out)
                check(f"{desc}: {sub}", r, out if not r else "")
        cws = P("cfgws"); os.makedirs(os.path.join(cws, "sub"), exist_ok=True)
        cbase = {"workspace": {"source": cws, "mount": "work"}, **NET_OFF}
        cfg_at("config lock: config at the workspace root", cbase, os.path.join(cws, "agentdev-config.json"), [
            ("config bound ro over itself", lambda o: f"{cws}/agentdev-config.json:/work/agentdev-config.json:ro" in podman_line(o)),
            ("ro overlay after the rw workspace", lambda o: podman_line(o).index(f"{cws}:/work:rw") < podman_line(o).index("agentdev-config.json:ro")),
            ("plan line names it", lambda o: "/work/agentdev-config.json" in line(o, "config lock:")),
        ])
        cfg_at("config lock: config in a workspace subfolder", cbase, os.path.join(cws, "sub", "p.json"), [
            ("bound at the nested path", lambda o: f"{cws}/sub/p.json:/work/sub/p.json:ro" in podman_line(o)),
        ])
        cfg_at("config lock: config in a read_write folder",
               {**base, "mounts": {"read_write": [{"src": cws, "dest": "/out"}]}}, os.path.join(cws, "rw.json"), [
            ("bound at the read_write dest", lambda o: f"{cws}/rw.json:/out/rw.json:ro" in podman_line(o)),
        ])
        cfg_at("config lock: ro workspace needs none",
               {"workspace": {"source": cws, "mount": "work", "mode": "ro"}, **NET_OFF}, os.path.join(cws, "ro.json"), [
            ("no overlay", lambda o: "ro.json:/work" not in podman_line(o)),
            ("plan says not needed", lambda o: "not needed" in line(o, "config lock:")),
        ])
        positive("config lock: config outside every mount", base, root, home, [
            ("plan says not needed", lambda o: "not needed" in line(o, "config lock:")),
            ("no overlay", lambda o: "case.json" not in podman_line(o)),
        ])
        real_cfg = P("real-cfg.json")
        with open(real_cfg, "w") as fh:
            json.dump(cbase, fh)
        link = os.path.join(cws, "linked.json")
        if not os.path.lexists(link):
            os.symlink(real_cfg, link)
        proc = subprocess.run([AGENTDEV, "-c", link, "--dry-run"], cwd=root, capture_output=True, text=True,
                              env={**os.environ, "HOME": home})
        check("config lock: symlinked config inside a writable mount is refused",
              proc.returncode != 0 and "could repoint it" in proc.stderr, proc.stdout + proc.stderr)

        positive("host-run review on a rw workspace", gbase, root, home, [
            ("review names the workspace", lambda o: gws in line(o, "host-run:")),
        ])
        positive("host-run review covers read_write", {**base, "workspace": {"source": ws, "mount": "work", "mode": "ro"},
                 "mounts": {"read_write": [{"src": P("out"), "dest": "/out"}]}}, root, home, [
            ("review names the read_write folder", lambda o: P("out") in line(o, "host-run:")),
            ("ro workspace not reviewed", lambda o: ws + " " not in line(o, "host-run:") + " "),
        ])
        positive("host-run review off when nothing is writable",
                 {**base, "workspace": {"source": ws, "mount": "work", "mode": "ro"}}, root, home, [
            ("plan says nothing writable", lambda o: "nothing writable" in line(o, "host-run:")),
        ])

        print(f"\nMATRIX: {PASS} passed, {FAIL} failed")
        return 1 if FAIL else 0
    finally:
        import shutil
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
