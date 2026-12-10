# Northstream Newsflow

Collects headlines from official chemical and environmental sources every hour
and publishes them as `data/news.json`, which the page at
https://northstream.com.au/newsflow/ reads.

- **Sources:** `sources.json` (official regulators, incident investigators and
  peer-reviewed journals only). Research feeds and broad regulators are
  keyword-filtered to contaminant topics.
- **Window:** only the last 7 days are kept (`window_days`). Older items drop out
  of the file automatically on the next run.
- **Content:** headlines, dates and links only. No article text is stored.
- **Schedule:** `.github/workflows/collect.yml` runs hourly. To refresh now,
  open the Actions tab, choose "Collect newsflow", then "Run workflow".
- **Cost:** free (public repository). Updates do not redeploy the website, so
  they use no Netlify credits.

## Add or remove a source
Edit `sources.json`. RSS and Atom feeds work as `"type": "rss"`. Test locally:

    python collector/collect.py --out /tmp/test.json

## Offline test
    python collector/collect.py --fixtures tests/fixtures --out /tmp/test.json
