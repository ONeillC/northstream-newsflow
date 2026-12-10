#!/usr/bin/env python3
"""Northstream Newsflow collector.

Reads sources.json, fetches each official feed, and writes data/news.json
holding only items from the last `window_days` days. Headlines, links and
dates only: no article text is stored or republished.

Standard library only, so the GitHub workflow needs no installs.
Run:  python collector/collect.py            (live fetch)
      python collector/collect.py --fixtures tests/fixtures   (offline test)
"""
import argparse
import hashlib
import html
import json
import re
import sys
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NOW = datetime.now(timezone.utc)

TOPICS = [
    ("PFAS", r"PFAS|PFOS|PFOA|PFHxS|perfluoro|polyfluoro|fluorinated|forever chemical|trifluoroacetic|\bTFA\b"),
    ("Plastics", r"microplastic|nanoplastic|plastic|tyre wear|tire wear|6PPD"),
    ("Endocrine disruptors", r"endocrine|bisphenol|phthalate"),
    ("Pesticides", r"pesticide|herbicide|insecticide|fungicide|glyphosate|neonicotinoid|chlorpyrifos"),
    ("Workplace safety", r"workplace|exposure limit|\bWHS\b|code of practice|silica|worker"),
    ("Incidents", r"explosion|fire|spill|release|leak|incident|fatal"),
    ("Enforcement", r"fine[ds]?\b|prosecut|penalt|enforceable undertaking|court|convicted|clean-?up order|ordered to"),
    ("Assessments", r"evaluation|assessment|inventory|categorisation|statement"),
    ("Water", r"water|wastewater|groundwater|drinking"),
    ("Asbestos", r"asbestos"),
]

MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july",
     "august", "september", "october", "november", "december"], 1)}
MONTHS.update({k[:3]: v for k, v in list(MONTHS.items())})


def parse_date(text):
    """Return an aware UTC datetime from the date formats these feeds use."""
    if not text:
        return None
    text = html.unescape(text).strip()
    try:
        d = parsedate_to_datetime(text)
        if d is not None:
            return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError, IndexError):
        pass
    try:
        d = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        pass
    m = re.search(r"(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})", text)  # "24 November 2026", "08 Dec 2026"
    if m and m.group(2).lower() in MONTHS:
        # Australian sources publish local dates; treat as midday AEST.
        return datetime(int(m.group(3)), MONTHS[m.group(2).lower()], int(m.group(1)), 2, 0, tzinfo=timezone.utc)
    return None


def clean(text):
    text = re.sub(r"<[^>]+>", " ", html.unescape(text or ""))
    return re.sub(r"\s+", " ", text).strip()


def local(tag):
    return tag.rsplit("}", 1)[-1].lower()


def child_text(el, *names):
    for c in el:
        if local(c.tag) in names:
            if local(c.tag) == "link" and c.get("href"):
                return c.get("href")
            if c.text:
                return c.text
    return None


def parse_feed(raw):
    """Parse RSS 2.0 or Atom into dicts with title, link, date, extra."""
    root = ET.fromstring(raw)
    out = []
    for el in root.iter():
        if local(el.tag) not in ("item", "entry"):
            continue
        title = clean(child_text(el, "title"))
        link = (child_text(el, "link", "guid") or "").strip()
        date_txt = child_text(el, "pubdate", "published", "updated", "date")
        desc = child_text(el, "description", "summary") or ""
        date = parse_date(date_txt)
        if date is None:
            # ScienceDirect puts "Available online 9 December 2026" in the description.
            m = re.search(r"Available online\s+(\d{1,2}\s+[A-Za-z]+\s+\d{4})", html.unescape(desc))
            if m:
                date = parse_date(m.group(1))
        if title and link:
            out.append({"title": title, "link": link, "date": date, "extra": clean(desc)[:300]})
    return out


def parse_nswepa(raw):
    out = []
    pat = re.compile(
        r"Published on:\s*(\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}).{0,600}?nsw-card__title.{0,300}?"
        r"<a href=\"([^\"]+)\"[^>]*>(.*?)</a>", re.S)
    for date_txt, href, title in pat.findall(raw):
        link = href if href.startswith("http") else "https://www.epa.nsw.gov.au" + href
        out.append({"title": clean(title), "link": link, "date": parse_date(date_txt), "extra": ""})
    return out


def fetch(url, ua, tries=2):
    headers = {"User-Agent": ua, "Accept": "application/rss+xml, application/xml, text/xml, text/html;q=0.8",
               "Accept-Language": "en-AU,en;q=0.8"}
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=45) as r:
                return r.read().decode("utf-8", errors="replace")
        except Exception:
            if attempt == tries - 1:
                raise


def tag_topics(text):
    return [name for name, pat in TOPICS if re.search(pat, text, re.I)][:3]


def item_id(link):
    return hashlib.sha1(link.encode()).hexdigest()[:12]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fixtures", help="read <id>.xml/.html from this folder instead of the web")
    ap.add_argument("--out", default=str(ROOT / "data" / "news.json"))
    args = ap.parse_args()

    cfg = json.loads((ROOT / "sources.json").read_text())
    window = timedelta(days=cfg.get("window_days", 7))
    cutoff = NOW - window
    out_path = Path(args.out)

    previous = {}
    prev_sources = set()
    prev_seen = {}
    if out_path.exists():
        try:
            prev = json.loads(out_path.read_text())
            previous = {i["id"]: i for i in prev.get("items", [])}
            prev_sources = {s["id"] for s in prev.get("sources", []) if s.get("ok")}
            prev_seen = {k: set(v) for k, v in prev.get("seen", {}).items()}
        except (ValueError, KeyError):
            pass

    items, status, seen = {}, [], {}
    for src in cfg["sources"]:
        st = {"id": src["id"], "name": src["name"], "group": src["group"], "home": src["home"], "ok": False, "count": 0}
        try:
            if args.fixtures:
                ext = "html" if src["type"].endswith("html") else "xml"
                raw = (Path(args.fixtures) / f"{src['id']}.{ext}").read_text()
            else:
                raw = fetch(src["url"], cfg["user_agent"])
            entries = parse_nswepa(raw) if src["type"] == "nswepa_html" else parse_feed(raw)
            flt = cfg["filters"].get(src.get("filter", ""), None)
            known = prev_seen.get(src["id"])  # every link this source listed last run
            seen[src["id"]] = sorted(item_id(e["link"]) for e in entries)
            for e in entries:
                if re.match(r"(Corrigendum|Erratum|Retraction|Expression of concern)", e["title"], re.I):
                    continue
                if flt and not re.search(flt, e["title"] + " " + (e["extra"] if src["group"] != "Research" else ""), re.I):
                    continue
                iid = item_id(e["link"])
                first_seen = previous.get(iid, {}).get("first_seen") or NOW.isoformat(timespec="seconds")
                if e["date"] is None and iid not in previous:
                    # Undated (journal) items count as new only if the source did not list them last run.
                    # On a source's first run everything is backlog, so nothing is shown yet.
                    if known is None or iid in known:
                        continue
                when = e["date"] or datetime.fromisoformat(first_seen)
                if when < cutoff or when > NOW + timedelta(days=2):
                    continue
                items[iid] = {
                    "id": iid,
                    "title": e["title"],
                    "link": e["link"],
                    "source": src["name"],
                    "source_id": src["id"],
                    "group": src["group"],
                    "published": e["date"].isoformat(timespec="seconds") if e["date"] else None,
                    "first_seen": first_seen,
                    "topics": tag_topics(e["title"]),
                }
                st["count"] += 1
            st["ok"] = True
        except Exception as exc:  # one broken source must not stop the rest
            st["error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
            if src["id"] in prev_seen:
                seen[src["id"]] = sorted(prev_seen[src["id"]])
            # keep that source's still-current items from the previous run
            for iid, old in previous.items():
                if old.get("source_id") == src["id"]:
                    when = datetime.fromisoformat(old["published"] or old["first_seen"])
                    if when >= cutoff:
                        items[iid] = old
                        st["count"] += 1
        status.append(st)

    def sort_key(i):
        return i["published"] or i["first_seen"]

    ordered = sorted(items.values(), key=sort_key, reverse=True)
    data = {
        "generated": NOW.isoformat(timespec="seconds"),
        "window_days": window.days,
        "sources": status,
        "watch_manually": cfg.get("watch_manually", []),
        "items": ordered,
        "seen": seen,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    unchanged = False
    if out_path.exists():
        try:
            old = json.loads(out_path.read_text())
            strip = lambda d: {k: v for k, v in d.items() if k != "generated"}
            unchanged = strip(old) == strip(data)
        except ValueError:
            pass
    if unchanged:
        print("No change since last run; file left as is.")
    else:
        out_path.write_text(json.dumps(data, indent=1, ensure_ascii=False))
    ok = sum(s["ok"] for s in status)
    print(f"{len(ordered)} items from {ok}/{len(status)} sources")
    for s in status:
        print(f"  {'OK ' if s['ok'] else 'ERR'} {s['name']}: {s['count']} {s.get('error', '')}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
