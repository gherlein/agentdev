#!/bin/bash
# cleanup.sh - scoped container teardown for the live tiers (sourced, not run).
#
# An interrupted test can leave an agent container or a proxy sidecar behind, so each tier
# removes leftovers on exit. That removal must touch only what THIS test run started: a
# blanket "remove every botbrig-labelled container" kills the operator's own running
# botbrig sessions.
#
#   PROXIES_BEFORE="$(botbrig_proxy_ids)"            # at test start
#   remove_own_containers "$ROOT" "$PROXIES_BEFORE"   # in the EXIT trap

# botbrig_proxy_ids -> the IDs of every botbrig sidecar (proxy or network sink) now present,
# sorted.
botbrig_proxy_ids() {
  { timeout 30 podman ps -a --filter label=botbrig.proxy -q 2>/dev/null
    timeout 30 podman ps -a --filter label=botbrig.sink -q 2>/dev/null; } | sort -u
}

# remove_own_containers ROOT PROXIES_BEFORE
#   Agent containers carry botbrig.home=<agent_folder>, and the tests keep every agent folder
#   under ROOT, so they are matched by that prefix. Sidecars carry no path, so only the
#   ones that did not exist when the test started are removed. A sink is removed only after
#   the agent containers that joined its network namespace.
remove_own_containers() {
  local root="$1" before="$2" id home
  while read -r id home; do
    [[ -n "$id" && "$home" == "$root"/* ]] || continue
    timeout 30 podman rm -f "$id" >/dev/null 2>&1 || true
  done < <(timeout 30 podman ps -a --filter label=botbrig.home \
             --format '{{.ID}} {{index .Labels "botbrig.home"}}' 2>/dev/null)
  comm -13 <(printf '%s\n' "$before") <(botbrig_proxy_ids) \
    | xargs -r timeout 30 podman rm -f >/dev/null 2>&1 || true
}
