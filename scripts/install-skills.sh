#!/bin/bash
# install-skills.sh - install botbrig's skills (skills/<name>/) into a skills store the
# way sm's install-skill does. The store ($1) is required and has no default, not even
# $SM_DEFAULT_STORE_DIR, so the skills never land in a folder sm does not read.
# Each skill's directory name must equal its frontmatter name. An identical installed
# copy is a no-op; a different one is refused (exit 3) unless FORCE=1. Each write is
# staged beside the store and renamed into place, so no partial skill is ever left.
# Afterwards run `sm sync` to place the skills into each agent's folder.
set -euo pipefail

here=$(cd "$(dirname "$0")/.." && pwd)
src="$here/skills"

store=${1:-}
if [[ -z "$store" ]]; then
  echo "Error: no skills store given. Usage: make install-skills SKILLS_DIR=<dir>" >&2
  echo "       Use a folder listed in sources of ~/.config/skills-mapper/config.json." >&2
  exit 2
fi
store=${store/#\~/$HOME}
[[ "$store" == /* ]] || store="$PWD/$store"
mkdir -p "$store"

name_re='^[a-z0-9]([a-z0-9-]*[a-z0-9])?$'
refused=0 installed=0 same=0

for dir in "$src"/*/; do
  dir=${dir%/}
  name=$(basename "$dir")
  [[ -f "$dir/SKILL.md" ]] || continue
  fm=$(awk 'NR==1 && $0!="---"{exit} NR>1 && $0=="---"{exit} /^name:/{sub(/^name:[ \t]*/,""); print; exit}' "$dir/SKILL.md")
  if ! [[ "$name" =~ $name_re ]] || [[ "$fm" != "$name" ]]; then
    echo "Error: skills/$name: directory name must match $name_re and equal frontmatter name (got '$fm')" >&2
    exit 1
  fi

  target="$store/$name"
  if [[ -e "$target" ]]; then
    if diff -rq "$dir" "$target" >/dev/null 2>&1; then
      echo "same       $name"; same=$((same + 1)); continue
    fi
    if [[ "${FORCE:-0}" != 1 ]]; then
      echo "refused    $name: $target exists and differs (FORCE=1 to replace)" >&2
      refused=$((refused + 1)); continue
    fi
  fi

  stage=$(mktemp -d "$store/.sm-stage-XXXXXX")
  cp -r "$dir/." "$stage/"
  chmod 755 "$stage"
  if [[ -e "$target" ]]; then
    old="$store/.sm-old-$name-$$"
    mv "$target" "$old"
    mv "$stage" "$target"
    rm -rf "$old"
  else
    mv "$stage" "$target"
  fi
  echo "installed  $name -> $target"; installed=$((installed + 1))
done

echo "install-skills: +$installed same=$same refused=$refused  (store: $store)"
echo "next: sm sync"
[[ $refused -eq 0 ]] || exit 3
