#!/usr/bin/env bash
# Aktualisiert die eingebundene trader-skill-Sammlung (MIT, Jake Schincariol).
#   scripts/sync_trader_skill.sh          -> kopiert vendor/trader-skill/trader-* nach .claude/skills/
#   scripts/sync_trader_skill.sh --update -> holt vorher den neuesten Stand von GitHub
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ "${1:-}" == "--update" ]]; then
  tmp="$(mktemp -d)"
  git clone --depth 1 https://github.com/Jakeschincariol/trader-skill "$tmp/trader-skill"
  rev="$(git -C "$tmp/trader-skill" rev-parse HEAD)"
  rm -rf vendor/trader-skill
  mkdir -p vendor/trader-skill
  (cd "$tmp/trader-skill" && tar --exclude=.git -cf - .) | (cd vendor/trader-skill && tar -xf -)
  printf "Quelle: https://github.com/Jakeschincariol/trader-skill\nCommit: %s\nStand: %s\nLizenz: MIT (siehe LICENSE)\n" "$rev" "$(date +%F)" > vendor/trader-skill.UPSTREAM.txt
  rm -rf "$tmp"
  echo "Bitte den neuen Stand prüfen (git diff vendor/), bevor du committest."
fi
for d in vendor/trader-skill/trader-*/; do
  name="$(basename "$d")"
  rm -rf ".claude/skills/$name"
  cp -R "$d" ".claude/skills/$name"
done
echo "Skills synchronisiert: $(ls -d .claude/skills/trader-* | xargs -n1 basename | tr '\n' ' ')"
