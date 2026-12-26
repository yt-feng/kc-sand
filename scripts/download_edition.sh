#!/usr/bin/env bash
# Downloads a private Chinese edition. No decrypted files are written to git.
set -euo pipefail
repo=${EDITION_REPO:-$(gh variable get SAND_EDITIONS_REPO -R yt-feng/kc-sand)}
base=${EDITION_DIR:-"$HOME/Documents/kc-sand/zh"}
key=${RESEARCH_KEY:-"$HOME/.config/kc-sand/research.agekey"}
umask 077
test -s "$key" || { echo "Missing local research identity" >&2; exit 1; }
run=${1:-$(gh api "repos/$repo/actions/artifacts?per_page=100" --jq '[.artifacts[]|select(.expired==false and (.name|startswith("sand-zh-")) and .workflow_run.head_branch=="main")][0].workflow_run.id // empty')}
[[ "$run" =~ ^[0-9]+$ ]] || { echo "No successful edition found" >&2; exit 1; }
attempt=$(gh api "repos/$repo/actions/runs/$run" --jq 'select(.path==".github/workflows/kc-sand-traveller.yml" and .status=="completed")|.run_attempt')
[[ "$attempt" =~ ^[0-9]+$ ]] || { echo "Expected a completed research run" >&2; exit 1; }
mkdir -p "$base"
dest="$base/$run-$attempt"
if [[ -s "$dest/index.json" ]]; then echo "$dest/index.html"; exit 0; fi
[[ ! -e "$dest" ]] || { echo "Destination already exists" >&2; exit 1; }
tmp=$(mktemp -d "$base/.download-XXXXXXXX")
trap 'rm -rf -- "$tmp"' EXIT
gh run download "$run" -R "$repo" -n "sand-zh-$run-$attempt" -D "$tmp"
age --decrypt -i "$key" -o "$tmp/translations.zip" "$tmp/translations.zip.age"
python3 -m zipfile -e "$tmp/translations.zip" "$tmp/book"
test -s "$tmp/book/index.json" && test -s "$tmp/book/index.html" || exit 1
mv "$tmp/book" "$dest"
echo "$dest/index.html"
