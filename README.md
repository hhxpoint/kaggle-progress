# kaggle-progress

Hand-drawn Kaggle progress charts (submission history + leaderboard rank & medal zones) and a
bilingual status block, refreshed by GitHub Actions.

Used by my competition repositories. Each repository keeps its own data and renders its own SVGs,
so private competitions stay private and the charts never depend on an external image host.

## What a caller needs

`competition.json`:

```json
{
  "slug": "name-that-llm",
  "title": "Name That LLM",
  "subtitle": "Kaggle · Name That LLM",
  "repo": "hhxpoint/name-that-llm",
  "better": "higher",
  "decimals": 3
}
```

`README.md` (Chinese) and `README.en.md` (English) with a status block:

```html
<!-- progress:start --><!-- progress:end -->
```

and the two charts:

```markdown
![提交历史](docs/submit_history.svg)
![排行榜名次与奖牌区](docs/rank_history.svg)
```

`.github/workflows/progress.yml`:

```yaml
name: Progress
on:
  schedule:
    - cron: "17 */6 * * *"
  workflow_dispatch:
permissions:
  contents: write
jobs:
  update:
    uses: hhxpoint/kaggle-progress/.github/workflows/update.yml@main
    secrets: inherit
```

Repository secrets: `KAGGLE_USERNAME`, `KAGGLE_KEY`.

## How it works

`kaggle_progress.py` runs in the competition repository:

1. `--fetch` pulls the recent submission list (Kaggle API) and the current rank / field size
   (`/api/v1/competitions/list`, group `entered`), appending new rows to
   `results/submissions.csv` and `results/leaderboard.csv`.
2. It redraws `docs/submit_history.svg` and `docs/rank_history.svg` — pure-stdlib SVG with the
   xkcd-style hand-drawn frame, medal-zone bands and live cutoffs.
3. It rewrites the status block in both READMEs (best score, rank, submissions, last update).
4. The workflow commits only when something changed.

When there is not enough data yet (no submissions, or fewer than two rank reads), the script draws a
placeholder card in the same style instead of a broken/empty chart.

The rank chart accumulates one read per run, so it appears after the second run (six hours after the
first) unless `results/leaderboard.csv` already has history.

## Local use

```bash
cd my-competition-repo
KAGGLE_USERNAME=... KAGGLE_KEY=... python /path/to/kaggle_progress.py --fetch
```
