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
notes="docs/releases/$tag.md"
release_states=$(gh api --paginate "repos/$GITHUB_REPOSITORY/releases?per_page=100" \
  --jq ".[] | select(.tag_name == \"$tag\") | if .draft then \"draft\" else \"published\" end")
if grep -Fxq published <<< "$release_states"; then
  echo "$tag already published; no release needed."
  exit 0
fi
test -s "$notes"
grep -Fx "# CodexDeck $version" "$notes"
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
if [[ -z "$remote_tag" ]]; then
  gh api --method POST "repos/$GITHUB_REPOSITORY/git/refs" \
    -f ref="refs/tags/$tag" -f sha="$GITHUB_SHA" >/dev/null
fi
# Retrying repairs the same draft. Its contents can be reviewed before publication.
if ! grep -Fxq draft <<< "$release_states"; then
  gh release create "$tag" --repo "$GITHUB_REPOSITORY" --verify-tag --draft \
    --title "CodexDeck $version" --notes-file "$notes"
fi
gh release upload "$tag" "${assets[@]/#/$dist/}" --repo "$GITHUB_REPOSITORY" --clobber
draft=$(gh release view "$tag" --repo "$GITHUB_REPOSITORY" --json url,assets,isDraft)
jq -e '.isDraft and all(.assets[]; .state == "uploaded")' <<< "$draft" >/dev/null
diff -u <(printf '%s\n' "${assets[@]}" | sort) <(jq -r '.assets[].name' <<< "$draft" | sort)
jq -r '.url' <<< "$draft"
