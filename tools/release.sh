#!/usr/bin/env bash
# Prepare a draft for a new source version after the caller's complete CI gate.
set -euo pipefail
cd "$(dirname "$0")/.."
: "${GITHUB_REPOSITORY:?}"
: "${GITHUB_SHA:?}"
test "$(git rev-parse HEAD)" = "$GITHUB_SHA"
version=$(python3 - <<'PY'
import ast
from pathlib import Path
for node in ast.parse(Path('src/codexdeck/config.py').read_text()).body:
    if isinstance(node, ast.Assign) and any(
        isinstance(target, ast.Name) and target.id == '__version__' for target in node.targets
    ):
        print(ast.literal_eval(node.value))
        break
else:
    raise SystemExit('Source version not found')
PY
)
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]
tag="v$version"
# Require a reviewed draft for this exact main commit. Never overwrite its body.
draft_id() {
  gh api --paginate "repos/$GITHUB_REPOSITORY/releases?per_page=100" |
    jq -esr --arg tag "$tag" --arg sha "$GITHUB_SHA" '
      [ .[][] | select(.tag_name == $tag) ]
      | if length != 1 then error("Expected one existing release")
        elif .[0].draft == false then "published"
        elif .[0].target_commitish != $sha or (.[0].body // "" | test("\\S") | not)
          or (.[0].body | type) != "string" then error("Review the draft target and notes")
        else .[0].id end'
}
draft=$(draft_id)
if [[ "$draft" == published ]]; then
  echo "$tag already published; no release needed."
  exit 0
fi
[[ "$draft" =~ ^[0-9]+$ ]]
# Existing tags are immutable: resume only when they identify this exact commit.
remote_tag=$(git ls-remote --tags origin "refs/tags/$tag" "refs/tags/$tag^{}")
if [[ -n "$remote_tag" ]]; then
  commit=$(awk '/\^\{\}$/ {print $1}' <<< "$remote_tag")
  if [[ -z "$commit" ]]; then commit=$(awk 'NR == 1 {print $1}' <<< "$remote_tag"); fi
  if [[ "$commit" != "$GITHUB_SHA" ]]; then
    echo "$tag points to $commit, expected $GITHUB_SHA." >&2
    exit 1
  fi
fi
dist=$(mktemp -d)
trap 'rm -rf -- "$dist"' EXIT
uv run --locked --with build python tools/build_suite.py --output "$dist"
uv run --locked python tools/verify_suite.py --dist "$dist"
uv run --locked python tools/verify_suite.py --dist "$dist" --custom-xdg
wheel="codexdeck-$version-py3-none-any.whl"
management_wheel="codexdeck_management-$version-py3-none-any.whl"
assets=("$wheel" "$wheel.sha256" "codexdeck-$version.tar.gz"
        "$management_wheel" "$management_wheel.sha256" "codexdeck_management-$version.tar.gz")
(
  cd "$dist"
  for asset in "${assets[@]}"; do test -s "$asset"; done
  sha256sum --check --strict "$wheel.sha256" "$management_wheel.sha256"
)
test "$(draft_id)" = "$draft"
if [[ -z "$remote_tag" ]]; then
  gh api --method POST "repos/$GITHUB_REPOSITORY/git/refs" \
    -f ref="refs/tags/$tag" -f sha="$GITHUB_SHA" >/dev/null
fi
# Recheck the draft after tag creation, including on manual retries.
test "$(draft_id)" = "$draft"
gh release upload "$tag" "${assets[@]/#/$dist/}" --repo "$GITHUB_REPOSITORY" --clobber
draft=$(gh release view "$tag" --repo "$GITHUB_REPOSITORY" --json url,assets,isDraft)
jq -e '.isDraft and all(.assets[]; .state == "uploaded")' <<< "$draft" >/dev/null
diff -u <(printf '%s\n' "${assets[@]}" | sort) <(jq -r '.assets[].name' <<< "$draft" | sort)
jq -r '.url' <<< "$draft"
