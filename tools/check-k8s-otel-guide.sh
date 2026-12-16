#!/usr/bin/env bash
# Check the dd-apm k8s-otel skills against Datadog's guide for coding agents
# (DataDog/opentelemetry-examples, ADAPT-EXISTING-CONFIG.md and INSTALL.md).
#
# Run it when bumping GUIDE_REV, with the candidate revision, before editing the skills:
#   tools/check-k8s-otel-guide.sh <new-revision>
# Without an argument, it checks the revision pinned in tests/embedded_skills.rs.
#
# It fails when:
#   - a rule ID (C-xx, O-xx, S-xx, A-xx) that the skills cite has no "### <ID>:" heading in the guide;
#   - a guide heading that the skills extract or name no longer exists;
#   - an upstream pull request that the skills cite (opentelemetry-examples#NNN) is merged and included in the
#     revision: the skills mark content copied from such a pull request, or a workaround it fixes, with
#     "remove when GUIDE_REV includes DataDog/opentelemetry-examples#NNN". Remove that content in the same bump.
#
# Needs curl, and gh authenticated to GitHub for the pull request check (skipped with a warning without it).
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
SKILLS=("$ROOT"/dd-apm/SKILL.md "$ROOT"/dd-apm/k8s-otel/*/SKILL.md "$ROOT"/dd-apm/docker-otel/*/SKILL.md)
REPO=DataDog/opentelemetry-examples
GUIDE_PATH=guides/kubernetes/configuration/opentelemetry-kube-stack/ddot
# Rule IDs that the skills name on purpose although the guide has no such rule
KNOWN_ABSENT_RULES=" C-05 "

REV=${1:-$(sed -n 's/.*GUIDE_REV=\([0-9a-f]\{40\}\).*/\1/p' "$ROOT/tests/embedded_skills.rs" | head -1)}
[ -n "$REV" ] || { echo "no revision given, and none found in tests/embedded_skills.rs" >&2; exit 2; }

WORK=$(mktemp -d); trap 'rm -rf "$WORK"' EXIT
for f in ADAPT-EXISTING-CONFIG.md INSTALL.md; do
  curl -fsSL -o "$WORK/$f" "https://raw.githubusercontent.com/$REPO/$REV/$GUIDE_PATH/$f"
done
GUIDE="$WORK/ADAPT-EXISTING-CONFIG.md"; INSTALL="$WORK/INSTALL.md"
echo "Guide revision: $REV"

failures=0
fail() { echo "FAIL: $*"; failures=$((failures + 1)); }

# 1. Rule IDs
rules=$(grep -ohE '\b[CSOA]-[0-9]{2}\b' "${SKILLS[@]}" | sort -u)
count=0
for id in $rules; do
  count=$((count + 1))
  case "$KNOWN_ABSENT_RULES" in *" $id "*)
    grep -q "^### $id:" "$GUIDE" && fail "$id is listed as absent, but the guide now has it: update KNOWN_ABSENT_RULES and the skills"
    continue;;
  esac
  grep -q "^### $id:" "$GUIDE" || fail "rule $id is cited by the skills but has no heading in the guide"
done
echo "Rule IDs checked: $count"

# 2. Headings. Extracted ones (awk -v h="...") are checked in the file they're read from; headings named in prose
# (`## ...`) are checked in the guide files, and are skipped when they're one of the skills' own headings.
own_headings="$WORK/own"; grep -hE '^#{2,3} ' "${SKILLS[@]}" | sort -u > "$own_headings"
count=0
while IFS= read -r line; do
  heading=$(printf '%s\n' "$line" | sed -n 's/.*-v h="\(#\{2,3\} [^"]*\)".*/\1/p')
  [ -n "$heading" ] || continue
  case "$line" in *INSTALL.md*) file=$INSTALL;; *) file=$GUIDE;; esac
  count=$((count + 1))
  grep -qxF "$heading" "$file" || fail "extracted heading \"$heading\" is missing from $(basename "$file")"
done < <(grep -h -- '-v h="#' "${SKILLS[@]}")
while IFS= read -r heading; do
  case "$heading" in *' '|*'\') continue;; esac  # cut at an inner backtick: not a whole heading
  grep -qxF "$heading" "$own_headings" && continue
  count=$((count + 1))
  grep -qxF "$heading" "$GUIDE" || grep -qxF "$heading" "$INSTALL" \
    || fail "heading \"$heading\" named by the skills is missing from the guide"
done < <(grep -ohE '`#{2,3} [^`]+`' "${SKILLS[@]}" | tr -d '`' | sort -u)
echo "Headings checked: $count"

# 3. Upstream pull requests that the skills wait on
prs=$(grep -ohE 'opentelemetry-examples(#|/pull/)[0-9]+' "${SKILLS[@]}" | grep -oE '[0-9]+$' | sort -un || true)  # none is valid
if ! command -v gh >/dev/null || ! gh auth status >/dev/null 2>&1; then
  echo "WARN: gh isn't installed or authenticated: skipped the check of pull requests $(echo $prs)"
else
  for pr in $prs; do
    merge=$(gh api "repos/$REPO/pulls/$pr" --jq 'if .merged_at then .merge_commit_sha else "" end' 2>/dev/null)
    if [ -z "$merge" ]; then
      echo "Pull request #$pr: not merged, keep what waits on it"
      continue
    fi
    status=$(gh api "repos/$REPO/compare/$merge...$REV" --jq .status 2>/dev/null)
    case "$status" in
      ahead|identical) fail "#$pr is merged and included in $REV: remove the skill content that waits on it" \
                         "($(grep -lE "opentelemetry-examples(#|/pull/)$pr\b" "${SKILLS[@]}" | sed "s|$ROOT/||" | tr '\n' ' '))";;
      *) echo "Pull request #$pr: merged after $REV, keep what waits on it";;
    esac
  done
fi

[ "$failures" -eq 0 ] && echo "OK" || { echo "$failures problem(s)"; exit 1; }
