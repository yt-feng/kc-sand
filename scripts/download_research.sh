#!/usr/bin/env bash
# Downloads the latest successful main run. No decrypted files are written to git.
set -euo pipefail
repo=yt-feng/kc-sand
base=${RESEARCH_DIR:-"$HOME/Documents/kc-sand/research"}
key=${RESEARCH_KEY:-"$HOME/.config/kc-sand/research.agekey"}
umask 077
test -s "$key" || { echo "Missing local research identity" >&2; exit 1; }
run=${1:-$(gh run list -R "$repo" -w middle-east-research.yml -b main --status success -L 1 --json databaseId --jq '.[0].databaseId')}
[[ "$run" =~ ^[0-9]+$ ]] || { echo "No successful collection found" >&2; exit 1; }
attempt=$(gh api "repos/$repo/actions/runs/$run" --jq 'select(.path==".github/workflows/middle-east-research.yml" and .status=="completed")|.run_attempt')
[[ "$attempt" =~ ^[0-9]+$ ]] || { echo "Expected a completed research run" >&2; exit 1; }
mkdir -p "$base"
dest="$base/$run-$attempt"
if [[ -s "$dest/index.json" ]]; then echo "$dest/index.md"; exit 0; fi
[[ ! -e "$dest" ]] || { echo "Destination already exists" >&2; exit 1; }
tmp=$(mktemp -d "$base/.download-XXXXXXXX")
trap 'rm -rf -- "$tmp"' EXIT
gh run download "$run" -R "$repo" -n "middle-east-research-$run-$attempt" -D "$tmp"
age --decrypt -i "$key" -o "$tmp/research.zip" "$tmp/research.zip.age"
python3 -m zipfile -e "$tmp/research.zip" "$tmp/book"
test -s "$tmp/book/index.json" && test -s "$tmp/book/index.md" || exit 1
mv "$tmp/book" "$dest"
echo "$dest/index.md"
