"""Fetch the feeds in feeds.json and write _site/index.html and _site/rss.xml."""
import calendar
import json
import os
import re
import sys
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from html import escape, unescape
from pathlib import Path
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

import feedparser

SITE_TITLE = "Daily Feed"
MAX_AGE_DAYS = 7
TIMEOUT_SECONDS = 15
DISPLAY_TZ = ZoneInfo("America/Toronto")
SITE_URL = os.environ.get("SITE_URL", "http://localhost:8000")  # set by deploy.yml
OUTPUT_DIR = Path("_site")

PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<link rel="alternate" type="application/rss+xml" title="{title}" href="rss.xml">
<style>
:root {{ color-scheme: light dark; }}
body {{ font: 1rem/1.5 system-ui, sans-serif; max-width: 42rem; margin: 0 auto; padding: 1.5rem 1rem; }}
h1 {{ margin: 0; }}
ul {{ list-style: none; padding: 0; }}
li {{ padding: .75rem 0; border-top: 1px solid #8884; overflow-wrap: anywhere; }}
li a {{ font-weight: 600; text-decoration: none; }}
li a:hover {{ text-decoration: underline; }}
small {{ display: block; opacity: .75; }}
</style>
</head>
<body>
<h1>{title}</h1>
<small>Updated {updated} · Last {days} days · <a href="rss.xml">RSS</a></small>
<ul>
{items}
</ul>
</body>
</html>
"""


def fetch(feed):
    """Return the feed's dated, linked articles. Raises if the feed is unusable."""
    request = Request(feed["url"], headers={"User-Agent": "Mozilla/5.0 (daily RSS aggregator)"})
    with urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        body = response.read()
    parsed = feedparser.parse(body, response_headers={"content-location": feed["url"]})
    if not parsed.entries:
        raise ValueError(f"no entries ({parsed.get('bozo_exception', 'empty feed')})")

    articles = []
    for entry in parsed.entries:
        date = entry.get("published_parsed") or entry.get("updated_parsed")
        link = entry.get("link", "")
        if not date or not link.startswith(("http://", "https://")):
            continue
        title = unescape(re.sub(r"<[^>]+>", "", entry.get("title", ""))).strip()
        articles.append({
            "title": title or link,
            "link": link,
            "source": feed["name"],
            "date": datetime.fromtimestamp(calendar.timegm(date), timezone.utc),
        })
    return articles


def fetch_all(feeds):
    """Fetch concurrently. A failing feed is logged and skipped."""
    articles, failed = [], 0
    with ThreadPoolExecutor(max_workers=10) as pool:
        futures = [(feed, pool.submit(fetch, feed)) for feed in feeds]
        for feed, future in futures:
            try:
                found = future.result()
                articles += found
                print(f"OK    {feed['name']}: {len(found)} articles")
            except Exception as error:
                failed += 1
                print(f"SKIP  {feed['name']}: {error!r}")
    if failed == len(feeds):
        sys.exit("Every feed failed; not replacing the published page.")
    return articles


def render_html(articles, now):
    items = "\n".join(
        f'<li><a href="{escape(a["link"])}">{escape(a["title"])}</a>'
        f'<small>{escape(a["source"])} · {a["date"].astimezone(DISPLAY_TZ):%b %d, %Y}</small></li>'
        for a in articles
    )
    return PAGE.format(
        title=escape(SITE_TITLE),
        updated=f"{now.astimezone(DISPLAY_TZ):%b %d, %Y %H:%M %Z}",
        days=MAX_AGE_DAYS,
        items=items or "<li>No recent articles.</li>",
    )


def render_rss(articles, now):
    rss = ET.Element("rss", version="2.0")
    channel = ET.SubElement(rss, "channel")
    ET.SubElement(channel, "title").text = SITE_TITLE
    ET.SubElement(channel, "link").text = SITE_URL
    ET.SubElement(channel, "description").text = f"Articles from the last {MAX_AGE_DAYS} days"
    ET.SubElement(channel, "lastBuildDate").text = format_datetime(now)
    for a in articles:
        item = ET.SubElement(channel, "item")
        ET.SubElement(item, "title").text = f"{a['title']} ({a['source']})"
        ET.SubElement(item, "link").text = a["link"]
        ET.SubElement(item, "guid").text = a["link"]
        ET.SubElement(item, "pubDate").text = format_datetime(a["date"])
    return ET.tostring(rss, encoding="utf-8", xml_declaration=True)


def main():
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=MAX_AGE_DAYS)
    feeds = json.loads(Path("feeds.json").read_text(encoding="utf-8"))
    articles = [a for a in fetch_all(feeds) if cutoff <= a["date"] <= now]
    articles.sort(key=lambda a: a["date"], reverse=True)

    OUTPUT_DIR.mkdir(exist_ok=True)
    (OUTPUT_DIR / "index.html").write_text(render_html(articles, now), encoding="utf-8")
    (OUTPUT_DIR / "rss.xml").write_bytes(render_rss(articles, now))
    print(f"Wrote {len(articles)} articles to {OUTPUT_DIR}/")


if __name__ == "__main__":
    main()
