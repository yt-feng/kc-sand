# kc-sand

Small GitHub Actions scraper for Arab News:

- `https://www.arabnews.com/videos`: latest 3 video items
- `https://www.arabnews.com/`: current homepage `Top Headlines`
- a verified recent 24 hour article list assembled from Arab News listing pages, feeds, and article metadata

See [ARCHITECTURE.md](./ARCHITECTURE.md) for the runner, Cloudflare fallback, video download, and VPS cleanup design.

The scheduled workflow runs on the `kc-sand-arabnews-vps` self-hosted runner with labels `kc-sand` and `arabnews-fixed-ip`; this reuses the same fixed-IP VPS approach used for WeChat draft uploads in `rpt_edit`, but with a separate runner registration and work directory.

If you move the workflow back to GitHub-hosted runners and they are challenged, set these repository secrets and rerun the workflow:

- `PLAYWRIGHT_PROXY_SERVER`, for example `http://host:port`
- `PLAYWRIGHT_PROXY_USERNAME`, optional
- `PLAYWRIGHT_PROXY_PASSWORD`, optional

As of 2026-06-12, a GitHub-hosted runner returned a `403` Cloudflare challenge without a proxy. The fixed-IP VPS can fetch real Arab News HTML with `curl`, while headless Playwright can still be challenged. The scraper therefore falls back to live `curl` HTML parsing when Playwright is blocked. The workflow uploads challenged HTML and screenshots as debug artifacts instead of committing empty data.

## Local Debug

```bash
npm install
npx playwright install chromium
npm run scrape
```

Outputs are written to:

- `data/latest.json`
- `data/latest.md`
- `data/recent-24h.json`
- `data/recent-24h.md`
- `archive/latest/`, with one folder per captured video/headline page
- `rendered-clips/YYYY-MM-DD/`, with downloaded video `.mp4` files in the same style as `bbg-show`
- `artifacts/` when a page is challenged, empty, or otherwise suspicious

## GitHub Actions

The workflow is `.github/workflows/scrape-arabnews.yml`.

It runs every 30 minutes and can also be started manually from the Actions tab. Successful runs commit updated `data/latest.json` and `data/latest.md` back to the repository.

Successful runs also commit `data/recent-24h.json` and `data/recent-24h.md`. That list is built in the Action run, not from local files: the scraper gathers candidate links from Arab News listing pages, RSS/Google News XML where useful, and category RSS feeds, then opens each candidate article and keeps only items whose article page exposes a publication time inside the last 24 hours. The JSON includes diagnostics for source counts, skipped candidates, and article errors.

The runner is expected to have FFmpeg and Chromium system libraries installed by the VPS owner/root user. The workflow itself installs Node dependencies and the Playwright Chromium browser, but it does not call `sudo apt-get` because the self-hosted runner user is intentionally not passwordless sudo.

Successful runs also commit page snapshots under `archive/latest/`. Each item folder contains:

- `metadata.json`
- `content.md`
- `page-text.txt`
- downloaded `image.*` when a main image is available
- links to downloaded `.mp4` files under `rendered-clips/YYYY-MM-DD/`

Video files are capped by `MAX_VIDEO_BYTES`, defaulting to 95 MB, to stay below GitHub's 100 MB per-file limit. Use Git LFS or release assets before increasing that cap.

The workflow does not reuse previously committed video URLs as a success path. If both Playwright and live `curl` fail to capture the required data, the run fails and uploads debug artifacts instead of committing stale data.

## Notes

Homepage cards do not always expose item-level publication timestamps. When no parseable timestamps are present, the scraper records the current homepage `Top Headlines` block at fetch time and notes that behavior in `data/latest.json`.

Arab News' all-site RSS and Google News XML can lag behind the live site. The recent 24 hour output therefore treats feeds as candidate sources only and verifies publication timestamps from article pages before including an item.

## Daily MENA intake for GateX

The independent [MENA RSS workflow](.github/workflows/mena-newsfeed.yml) runs on a GitHub-hosted Linux runner at 22:17 UTC (06:17 in Beijing on the next date) and supports a manual main-branch run. It does not depend on the Arab News browser runner. A push to a matching development branch tests collection without sending data.

[The registry](config/mena-feeds.json) contains 68 RSS channels and one Atom feed. Keep IDs and publisher origins aligned with the GateX receiver. The collector reads the current feed window, retains up to 15 distinct items per channel from the previous 36 hours, and removes tracking links and duplicates. A short feed window may omit stories published between checks. It stores publisher links, bounded excerpts and image metadata only. Partial failures are reported per ID. Fewer than 23 healthy feeds, 20 stories or five active English feeds stops delivery.

Only the delivery step receives the dedicated MENA_IMPORT_TOKEN. A successful run checks the saved generation and counts via an authenticated readback. Timeouts trigger a read before a retry. The public repository does not contain snapshots. GateX stages all languages privately, selects topical headlines for the monitor, and uses eligible English records in its next fixed daily edition. Its existing Chinese publication review and digest schedules remain independent.

Run the offline fixtures with Python 3.12 using `python3 -B -m unittest discover -s test -p 'test_*_mena.py'`.

## Daily Middle East research

[Middle East research](.github/workflows/middle-east-research.yml) runs on GitHub-hosted Linux at 23:43 UTC (07:43 Beijing time the next day). It is independent of Arab News and the GateX news feed. No machine at home needs to be online.

- [ME Council](https://mecouncil.org/afkar-articles/) covers English Afkār articles and [publications](https://mecouncil.org/publications/).
- [AGSI](https://agsi.org/analysis/) covers analyses and [research publications](https://agsi.org/media-type/publications/).
- [US Middle East Institute](https://mei.edu/research-commentary/) covers reports, policy memos, analysis, briefs and commentary. Excerpts for articles published by other outlets are marked separately.

The default window includes the current UTC date and six preceding dates. Daily snapshots overlap so delayed articles and short outages can be recovered. Repeated URLs within a run are collapsed. A manual run can request 1–31 days of available listings. Publisher pagination and candidate limits mean long windows are best effort. Optional historical PDF checks go under `controls/` separately from current results.

The job uses read-only repository permissions. It packages `index.md`, `index.json` and dated folders with metadata, webpage text or excerpts, original publisher PDFs and any text extracted from those PDFs. It saves attachments only when the article offers a qualifying download. Scans can lack extractable text. It does not generate PDFs from HTML. A missing original is normal. A broken listing, unreadable attachment or extraction error fails the job and preserves available partial results.

The repository variable `RESEARCH_AGE_RECIPIENT` holds the public age recipient. Only the encrypted package is uploaded, with 30 days of retention. Keep the matching private identity outside git and back it up securely. The workflow cannot decrypt the archive. To retrieve the newest successful main run with GitHub CLI, Python 3 and age installed, run:

```bash
bash scripts/download_research.sh
```

The script accepts an optional numeric run ID for a particular run (including a partial collection). Its defaults are `~/.config/kc-sand/research.agekey` for the local identity and `~/Documents/kc-sand/research/` for the destination. Set `RESEARCH_KEY` or `RESEARCH_DIR` to override these defaults. The script prints the local index path and leaves earlier runs intact.

Offline tests use Python 3.12 with `scripts/research-requirements.txt` installed:

```bash
python -B -m unittest discover -s test -p 'test_research*.py'
```

## Simplified Chinese editions

The publishing workflow in the editing repository checks out a pinned revision of these scripts. It runs at 00:12 UTC (08:12 Beijing time) with an overlapping seven-day window. The original research archive above continues independently.

- Only new source URLs advance to translation. PDF bytes are verified before extraction via the shared MinerU task ledger. A PDF content hash identifies a reusable extraction. A public excerpt stays labeled as an excerpt unless a matching original is available.
- GitHub-hosted Linux runners translate paragraphs using a checksum-pinned Tencent Hy-MT2 model and llama.cpp. No paid translation API is involved. The model and the inference process run on the same hosted worker. The articles are assembled in source order and checked for missing sections.
- An encrypted handoff separates translation and image creation from the fixed-IP uploader. The latter receives the account secrets only for the official draft interface. It checks returned titles, visible content, source links and covers. A saved receipt survives later manual edits or deletions. A pending request with an uncertain outcome must be reconciled before a new submission.
- The manual preview option stops before delivery. A previous translation run ID can be supplied to rebuild the edition and reconcile its drafts. The initial option adds the two historical reports to a 14-day backfill. No mass send or public release is performed.

Use `bash scripts/download_edition.sh RUN_ID` to download and open the index path printed by the script. Omit the ID to look for a recent main-branch edition. The helper uses the existing research age identity and stores private files under `~/Documents/kc-sand/zh/`. The repository variable `SAND_EDITIONS_REPO` identifies the publishing repository. Set `EDITION_REPO` or `EDITION_DIR` to override the repository or the download location.

For offline coverage, install `scripts/research-requirements.txt`, Pillow and CJK fonts. Set `RPT_SCRIPTS` to the editing repository's scripts directory to include its ledger fixture. Run `python -B -m unittest discover -s test -p 'test_*research*.py'`. Model inference is guarded separately and runs only on hosted Linux workers.
