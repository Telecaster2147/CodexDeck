#!/usr/bin/env bash
# Prepare a bilingual draft locally. Publication stays a separate reviewed step.
set -euo pipefail
cd "$(dirname "$0")/.."
repo=Telecaster2147/CodexDeck
version=$(python3 -c 'import ast; print(next(n.value.value for n in ast.parse(open("src/codexdeck/config.py").read()).body if isinstance(n, ast.Assign) and getattr(n.targets[0],"id","")=="__version__"))')
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]
tag=v$version
notes=".local/releases/$tag"
for file in "$notes.md" "$notes.en.md"; do
  test -f "$file" && test ! -L "$file" && grep -Fxq "# CodexDeck $version" "$file" || exit 1
done
body=$(
  printf '# CodexDeck %s\n\n' "$version"
  printf '<details>\n<summary>English release notes</summary>\n\n'
  sed '1d; /\/docs\/releases\//d' "$notes.en.md"
  printf '\n</details>\n\n'
  sed '1d; /\/docs\/releases\//d' "$notes.md"
)
if [[ "${1:-}" == --preview ]]; then
  printf '%s\n' "$body"
  exit 0
fi
[[ $# == 0 && "$(git branch --show-current)" == main && -z "$(git status --porcelain)" ]]
sha=$(git rev-parse HEAD)
test "$(gh api "repos/$repo/branches/main" --jq .commit.sha)" = "$sha"
existing=$(gh api --paginate "repos/$repo/releases?per_page=100" --jq ".[] | select(.tag_name == \"$tag\") | .id")
if [[ -n "$existing" ]]; then
  echo "$tag already has a release. Review it before retrying." >&2
  exit 1
fi
jq -n --arg tag "$tag" --arg sha "$sha" --arg title "CodexDeck $version" --arg body "$body" \
  '{tag_name:$tag, target_commitish:$sha, name:$title, body:$body, draft:true}' |
  gh api --method POST "repos/$repo/releases" --input - --jq .html_url
