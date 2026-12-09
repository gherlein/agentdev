#!/bin/bash
# mounts.sh - build the podman mount plan from the config. Everything the container
# sees that is not in the base image comes from here: the workspace, files injected
# into it (workspace.files), the agent's home (mounts.agent_folder) with optional
# history/memory redirects, extra read-only/read-write folders, and tty devices.
# Container-side target collisions are fatal.
#
# Populates: WORKSPACE_MOUNT, VOLUME_MOUNTS, HOME_MOUNTS, DEVICE_MOUNTS (arrays),
# MOUNTS_CONTENT (the in-container ~/mounts map), GIT_LOCK_COUNT and HOSTRUN_ROOTS (the
# writable host folders reviewed after the run), and CONFIG_LOCK (the config file's
# read-only overlay, "HOST -> CONTAINER", or empty when no writable mount holds it). collect_ssh_mount sets SSH_MOUNT /
# SSH_AGENT. Requires $LIBDIR, python3, the config globals, agents.sh, and (for the
# home layout + redirects) OS_AGENT and ENC from the launcher. mkdir side effects are
# skipped when DRY_RUN=yes.

RESERVED_TARGETS=(
  /home/developer/.ssh
  /home/developer/.ssh/known_hosts
  /home/developer/mounts
  /home/developer/.agentdev-prompt
  /ssh-agent
)

declare -A USED_TARGETS

# assert_not_protected SRC DESC - abort if a bind-mount source is, is inside, or contains
# a host path that holds the operator's credentials: ~/.ssh (private keys), and the host
# claude config (~/.claude, ~/.claude.json, $CLAUDE_CONFIG_DIR: login token, hooks,
# settings). Both the literal and the symlink-resolved forms are compared, so neither a
# link to ~/.ssh nor a folder holding a link's target gets through. workspace.ssh and
# host_login are the designed ways in: the first mounts only known_hosts, the second a
# per-run copy, and neither calls this.
assert_not_protected() {
  local src="$1" desc="$2" s p
  local -a protected=("$HOME/.ssh" "$HOME/.claude" "$HOME/.claude.json")
  [[ -n "${CLAUDE_CONFIG_DIR:-}" ]] && protected+=("$CLAUDE_CONFIG_DIR")
  local -a forms=("$(realpath -ms "$src")" "$(realpath -m "$src")")
  local -a pforms=()
  for p in "${protected[@]}"; do pforms+=("$(realpath -ms "$p")" "$(realpath -m "$p")"); done
  for s in "${forms[@]}"; do
    for p in "${pforms[@]}"; do
      if [[ "$s" == / || "$s" == "$p" || "$s" == "$p"/* || "$p" == "$s"/* ]]; then
        echo "Error: $desc: $src exposes a protected host path ($p)." >&2
        echo "       agentdev never mounts ~/.ssh or the host claude config. Copy what the agent" >&2
        echo "       needs into its own folder; use workspace.ssh or host_login for keys and login." >&2
        exit 1
      fi
    done
  done
}

register_target() {
  local target="$1" desc="$2"
  if [[ -n "${USED_TARGETS[$target]:-}" ]]; then
    echo "Error: mount target collision on '$target'" >&2
    echo "       requested by:    $desc" >&2
    echo "       already used by: ${USED_TARGETS[$target]}" >&2
    exit 1
  fi
  USED_TARGETS["$target"]="$desc"
}

# resolve_dir PATH DESC -> normalized path of an existing, readable directory, else abort.
resolve_dir() {
  local path="$1" desc="$2" r
  if ! r=$(realpath -e "$path" 2>/dev/null) || [[ ! -d "$r" ]]; then
    echo "Error: $desc: not an existing directory: $path" >&2; exit 1
  fi
  [[ -r "$r" ]] || { echo "Error: $desc: not readable: $r" >&2; exit 1; }
  printf '%s\n' "$r"
}

# resolve_file PATH DESC -> normalized path of an existing, readable file, else abort.
resolve_file() {
  local path="$1" desc="$2" r
  if ! r=$(realpath -e "$path" 2>/dev/null) || [[ ! -f "$r" ]]; then
    echo "Error: $desc: not an existing file: $path" >&2; exit 1
  fi
  [[ -r "$r" ]] || { echo "Error: $desc: not readable: $r" >&2; exit 1; }
  printf '%s\n' "$r"
}

_add() {   # SRC TARGET MODE DESC -> append a -v with the collision and protected-path checks
  local src="$1" target="$2" mode="$3" desc="$4"
  assert_not_protected "$src" "$desc"
  register_target "$target" "$desc"
  VOLUME_MOUNTS+=("-v" "${src}:${target}:${mode}")
  local label="read-only"; [[ "$mode" == rw ]] && label="read-write"
  printf 'Mounting (%s): %s -> %s\n' "$label" "$src" "$target" >&2
  MOUNTS_CONTENT+="$src -> ${target} (${label})\n"
}

# collect_mounts DIR_NAME - DIR_NAME is the resolved workspace mount name.
collect_mounts() {
  local dir="$1"
  WORKSPACE_MOUNT=(); VOLUME_MOUNTS=(); DEVICE_MOUNTS=(); HOME_MOUNTS=()
  GIT_LOCK_COUNT=0; HOSTRUN_ROOTS=(); WRITABLE_PAIRS=(); CONFIG_LOCK=""
  MOUNTS_CONTENT="# agentdev mount map\n# HOST PATH -> CONTAINER PATH (mode)\n"
  USED_TARGETS=()

  register_target "/$dir" "workspace"
  local r; for r in "${RESERVED_TARGETS[@]}"; do USED_TARGETS["$r"]="reserved"; done

  assert_not_protected "$WS_SOURCE" "workspace.source"
  WORKSPACE_MOUNT=("-v" "$WS_SOURCE:/$dir:$WS_MODE")
  MOUNTS_CONTENT+="$WS_SOURCE -> /$dir ($WS_MODE)\n"
  if [[ "$WS_MODE" == rw ]]; then
    HOSTRUN_ROOTS+=("$WS_SOURCE")
    WRITABLE_PAIRS+=("$WS_SOURCE"$'\t'"/$dir")
    _lock_git "$WS_SOURCE" "/$dir"
  fi

  _mount_files "$dir"
  _mount_home
  _mount_folders read_only ro
  _mount_folders read_write rw
  _lock_config

  local d
  for d in "${TTY_DEVICES[@]:-}"; do
    [[ -n "$d" ]] || continue
    [[ -c "$d" || -b "$d" ]] || { echo "Error: mounts.tty_devices: not a device: $d" >&2; exit 1; }
    DEVICE_MOUNTS+=("--device" "$d")
    echo "Device passthrough:    $d" >&2
  done
  return 0
}

# _mount_files - workspace.files: host files bind-mounted read-only into the working dir.
_mount_files() {
  local dir="$1" src name rsrc
  [[ "$CONFIG_PRESENT" == yes ]] || return 0
  while IFS=$'\t' read -r src name; do
    [[ -n "$src" && -n "$name" ]] || continue
    rsrc=$(resolve_file "$(anchor_path "$src")" "workspace.files \"$src\"")
    _add "$rsrc" "/$dir/$name" ro "workspace.files $src"
  done < <(_json rows "$JSON_CONFIG" "workspace.files" source name 2>/dev/null || true)
}

# _mount_folders KEY MODE - mounts.read_only / mounts.read_write, { src, dest } pairs.
_mount_folders() {
  local key="$1" mode="$2" src dest rsrc
  [[ "$CONFIG_PRESENT" == yes ]] || return 0
  while IFS=$'\t' read -r src dest; do
    [[ -n "$src" && -n "$dest" ]] || continue
    [[ "$dest" == /* ]] || { echo "Error: mounts.$key: dest must be an absolute container path: $dest" >&2; exit 1; }
    rsrc=$(resolve_dir "$(anchor_path "$src")" "mounts.$key \"$src\"")
    _add "$rsrc" "$dest" "$mode" "mounts.$key $src"
    if [[ "$mode" == rw ]]; then
      HOSTRUN_ROOTS+=("$rsrc")
      WRITABLE_PAIRS+=("$rsrc"$'\t'"$dest")
      _lock_git "$rsrc" "$dest"
    fi
  done < <(_json rows "$JSON_CONFIG" "mounts.$key" src dest 2>/dev/null || true)
}

# _lock_config - the agent must not edit its own launch settings. If the config file lies
# under any writable mount, bind it read-only over itself at its container path, so an
# edit, a rename onto it, or an unlink fails (EBUSY/EROFS) and the next launch reads what
# the operator wrote. A config reached through a symlink that itself sits in a writable
# mount is refused: the agent could repoint the link even though the target is locked.
_lock_config() {
  [[ "$CONFIG_PRESENT" == yes && -f "$JSON_CONFIG" ]] || return 0
  local real lit pair root cont rroot
  real=$(realpath -e "$JSON_CONFIG")
  lit="$(realpath -e "$(dirname "${JSON_CONFIG_GIVEN:-$JSON_CONFIG}")")/$(basename "${JSON_CONFIG_GIVEN:-$JSON_CONFIG}")"
  for pair in "${WRITABLE_PAIRS[@]:-}"; do
    [[ -n "$pair" ]] || continue
    root=${pair%%$'\t'*}; cont=${pair#*$'\t'}
    rroot=$(realpath -m "$root")
    if [[ -L "$lit" && "$lit" == "$rroot"/* ]]; then
      echo "Error: config ${JSON_CONFIG_GIVEN:-$JSON_CONFIG} is a symlink inside a writable mount ($root); the agent could repoint it. Launch with -c $real instead." >&2
      exit 1
    fi
    if [[ "$real" == "$rroot"/* ]]; then
      _add "$real" "$cont${real#"$rroot"}" ro "config lock $real"
      CONFIG_LOCK="$real -> $cont${real#"$rroot"}"
    fi
  done
  return 0
}

# _lock_git HOST_ROOT CONTAINER_ROOT - a writable mount must not let the agent change what
# git runs on the host later: hooks, and config (core.hooksPath, core.fsmonitor, filter
# drivers, aliases, include.path). Every git dir under HOST_ROOT, and the submodule and
# worktree git dirs inside each, gets its hooks dir and config files bound read-only over
# the writable mount. git rewrites config by renaming a lock file onto it, which fails on a
# bind-mounted file, so in-container `git config` / `git remote add` / `git push -u`
# tracking writes fail by design. A missing hooks dir or config is created first (a real
# run only) so the agent cannot create one. A .git *file* (a linked worktree or submodule
# checkout) points at a git dir elsewhere; it is reported, and locked only if that git dir
# is itself under a writable mount.
_lock_git() {
  local root="$1" cont_root="$2" gd sub
  while IFS= read -r -d '' gd; do
    if [[ -f "$gd" ]]; then
      echo "git lock: $gd is a gitdir file; the git dir it points to is not under this mount and is not locked." >&2
      continue
    fi
    _lock_gitdir "$gd" "$root" "$cont_root" hooks
    if [[ -d "$gd/modules" ]]; then
      while IFS= read -r -d '' sub; do
        _lock_gitdir "$(dirname "$sub")" "$root" "$cont_root" hooks
      done < <(find "$gd/modules" -name HEAD -type f -print0)
    fi
    if [[ -d "$gd/worktrees" ]]; then
      while IFS= read -r -d '' sub; do
        _lock_gitdir "$(dirname "$sub")" "$root" "$cont_root" no-hooks
      done < <(find "$gd/worktrees" -mindepth 2 -maxdepth 2 -name HEAD -type f -print0)
    fi
  done < <(find "$root" -name .git -prune -print0)
}

# _lock_gitdir GITDIR HOST_ROOT CONTAINER_ROOT hooks|no-hooks - bind one git dir's hooks
# and config read-only. A linked worktree's git dir has no hooks of its own (they are the
# main git dir's), only an optional config.worktree.
_lock_gitdir() {
  local gd="$1" root="$2" cont_root="$3" hooks="$4" rel
  rel="${gd#"$root"}"
  if [[ "$hooks" == hooks ]]; then
    [[ "$DRY_RUN" == yes ]] || mkdir -p "$gd/hooks"
    _add "$gd/hooks" "$cont_root$rel/hooks" ro "git lock $gd/hooks"
    [[ "$DRY_RUN" == yes || -e "$gd/config" ]] || : > "$gd/config"
    _add "$gd/config" "$cont_root$rel/config" ro "git lock $gd/config"
  fi
  [[ -f "$gd/config.worktree" ]] && _add "$gd/config.worktree" "$cont_root$rel/config.worktree" ro "git lock $gd/config.worktree"
  GIT_LOCK_COUNT=$((GIT_LOCK_COUNT + 1))
}

# _mount_home - mount the agent's home dir(s) from agent_folder (pre-creating an
# empty, host-owned home when the folder is new), then overlay the optional history
# and memory redirects at the agent-specific path agentdev knows.
_mount_home() {
  local item kind host cont
  if [[ -n "$MNT_AGENT_FOLDER" ]]; then
    [[ "$DRY_RUN" == yes ]] || mkdir -p "$MNT_AGENT_FOLDER"
    while IFS=$'\t' read -r item kind; do
      [[ -n "$item" ]] || continue
      host="$MNT_AGENT_FOLDER/$item"; cont="$AGENT_HOME/$item"
      if [[ "$DRY_RUN" != yes ]]; then
        # A home file is a JSON config, and claude aborts its first headless run on an empty
        # (unparseable) one, so a missing or empty file is seeded as an empty object.
        if [[ "$kind" == dir ]]; then mkdir -p "$host"; else [[ -s "$host" ]] || printf '{}\n' > "$host"; fi
      fi
      assert_not_protected "$host" "mounts.agent_folder ($item)"
      register_target "$cont" "agent home ($item)"
      HOME_MOUNTS+=("-v" "$host:$cont:rw")
      MOUNTS_CONTENT+="$host -> $cont (read-write)\n"
      [[ "$kind" == dir ]] && WRITABLE_PAIRS+=("$host"$'\t'"$cont")
    done < <(agent_home_items "$OS_AGENT")
  fi

  local hist mem
  if [[ -n "$MNT_HISTORY" ]]; then
    hist=$(agent_history_dest "$OS_AGENT" "$ENC")
    [[ -n "$hist" ]] || { echo "Error: agent '$OS_AGENT' has no separable history folder; remove mounts.history." >&2; exit 1; }
    assert_not_protected "$MNT_HISTORY" "mounts.history"
    [[ "$DRY_RUN" == yes ]] || mkdir -p "$MNT_HISTORY"
    register_target "$hist" "mounts.history"
    HOME_MOUNTS+=("-v" "$MNT_HISTORY:$hist:rw")
    WRITABLE_PAIRS+=("$MNT_HISTORY"$'\t'"$hist")
    MOUNTS_CONTENT+="$MNT_HISTORY -> $hist (read-write)\n"
  fi
  if [[ -n "$MNT_MEMORY" ]]; then
    mem=$(agent_memory_dest "$OS_AGENT" "$ENC")
    [[ -n "$mem" ]] || { echo "Error: agent '$OS_AGENT' has no separable memory folder; remove mounts.memory." >&2; exit 1; }
    assert_not_protected "$MNT_MEMORY" "mounts.memory"
    [[ "$DRY_RUN" == yes ]] || mkdir -p "$MNT_MEMORY"
    register_target "$mem" "mounts.memory"
    HOME_MOUNTS+=("-v" "$MNT_MEMORY:$mem:rw")
    WRITABLE_PAIRS+=("$MNT_MEMORY"$'\t'"$mem")
    MOUNTS_CONTENT+="$MNT_MEMORY -> $mem (read-write)\n"
  fi
}

# collect_ssh_mount - workspace.ssh: forward the ssh-agent socket and mount only
# ~/.ssh/known_hosts read-only. Private key files never enter the container: the agent can
# sign with the loaded keys while the run lasts but cannot copy them out. ~/.ssh/config is
# left out too: its Include, ProxyCommand and IdentityFile lines name host paths.
collect_ssh_mount() {
  SSH_MOUNT=(); SSH_AGENT=()
  [[ "$WS_SSH" == true ]] || return 0
  [[ -f "$HOME/.ssh/known_hosts" ]] && SSH_MOUNT=("-v" "$HOME/.ssh/known_hosts:/home/developer/.ssh/known_hosts:ro")
  if [[ -n "${SSH_AUTH_SOCK:-}" && -S "${SSH_AUTH_SOCK:-}" ]]; then
    SSH_AGENT=("-v" "$SSH_AUTH_SOCK:/ssh-agent" "-e" "SSH_AUTH_SOCK=/ssh-agent")
  fi
}
