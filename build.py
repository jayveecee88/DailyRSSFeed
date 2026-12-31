"""Fetch the feeds in feeds.json and write _site/index.html and _site/rss.xml."""
import calendar
import json
import os
import re
import sys
import textwrap
import xml.etree.ElementTree as ET
from collections import Counter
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
MAX_PER_FEED = 5
STAR_HOURS = 48
SUMMARY_LENGTH = 200  # characters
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
li {{ display: flex; gap: .5rem; padding: .75rem 0; border-top: 1px solid #8884; overflow-wrap: anywhere; }}
li div {{ flex: 1; }}
li nav {{ display: flex; flex-direction: column; }}
li button {{ width: 2.75rem; height: 2.75rem; border: 0; font-size: 1.25rem; }}
li.read div {{ opacity: .45; }}
.hide-read li.read {{ display: none; }}
button {{ background: none; color: inherit; font: inherit; border: 1px solid #8888; border-radius: .5rem; cursor: pointer; }}
#hide-read {{ margin: .75rem .75rem 0 0; padding: .5rem .75rem; }}
h2 {{ margin: 2rem 0 0; font-size: 1.25rem; }}
[hidden] {{ display: none; }}
#end {{ text-align: center; padding: 1.5rem 0; border-top: 1px solid #8884; }}
li a {{ font-weight: 600; text-decoration: none; }}
li a:hover {{ text-decoration: underline; }}
small {{ display: block; opacity: .75; }}
p {{ margin: .25rem 0 0; font-size: .9rem; }}
</style>
</head>
<body>
<h1>{title}</h1>
<small>Updated {updated} · Last {days} days · <a href="rss.xml">RSS</a></small>
<button id="hide-read">Hide read</button>
<a id="star-count" href="#starred" hidden></a>
<ul>
{items}
</ul>
<section id="starred" hidden>
<h2>Starred</h2>
<ul></ul>
</section>
<p id="end">You're all caught up.</p>
<script>const STAR_HOURS = {star_hours};{script}</script>
</body>
</html>
"""

# Read marks and stars live in the browser's localStorage, so they are per device.
SCRIPT = """
const load = (key, fallback) => {
  try { return JSON.parse(localStorage.getItem(key)) ?? fallback; } catch { return fallback; }
};
const save = (key, value) => {
  try { localStorage.setItem(key, JSON.stringify(value)); } catch {}
};
const items = [...document.querySelectorAll("li[data-link]")];
const links = new Set(items.map(li => li.dataset.link));
const read = new Set(load("read", []).filter(link => links.has(link)));
let hideRead = load("hideRead", false);
const toggle = document.getElementById("hide-read");
// Stars keep a copy of the article, so they outlast its time on the page.
const stars = load("stars", {});
const starred = document.getElementById("starred");
const starCount = document.getElementById("star-count");

function setButton(button, text, label) {
  button.textContent = text;
  button.ariaLabel = button.title = label;
}

function renderStars() {
  for (const [link, star] of Object.entries(stars)) {
    if (Date.now() - star.at >= STAR_HOURS * 3600000) delete stars[link];
  }
  const entries = Object.entries(stars);
  starred.hidden = starCount.hidden = entries.length === 0;
  starCount.textContent = `\u2605 ${entries.length} starred`;
  starred.querySelector("ul").replaceChildren(...entries.map(([link, star]) => {
    const li = document.createElement("li");
    li.innerHTML = "<div><a></a><small></small><p></p></div><nav><button></button></nav>";
    const a = li.querySelector("a");
    a.href = link;
    a.textContent = star.title;
    const hours = Math.ceil(STAR_HOURS - (Date.now() - star.at) / 3600000);
    li.querySelector("small").textContent = `${star.meta} \u00b7 ${hours}h left`;
    li.querySelector("p").textContent = star.summary;
    const button = li.querySelector("button");
    setButton(button, "\u2605", "Remove star");
    button.addEventListener("click", () => { delete stars[link]; render(); });
    return li;
  }));
  save("stars", stars);
}

function render() {
  renderStars();
  for (const li of items) {
    const isRead = read.has(li.dataset.link);
    const isStarred = li.dataset.link in stars;
    li.classList.toggle("read", isRead);
    setButton(li.querySelector(".mark"), isRead ? "\u21ba" : "\u2713", isRead ? "Mark unread" : "Mark read");
    setButton(li.querySelector(".star"), isStarred ? "\u2605" : "\u2606", isStarred ? "Remove star" : "Star");
  }
  document.body.classList.toggle("hide-read", hideRead);
  toggle.textContent = hideRead ? "Show read" : "Hide read";
  save("read", [...read]);
  save("hideRead", hideRead);
}

for (const li of items) {
  const link = li.dataset.link;
  li.querySelector("a").addEventListener("click", () => { read.add(link); render(); });
  li.querySelector(".star").addEventListener("click", () => {
    if (link in stars) delete stars[link];
    else stars[link] = {
      title: li.querySelector("a").textContent,
      meta: li.querySelector("small").textContent,
      summary: li.querySelector("p")?.textContent ?? "",
      at: Date.now(),
    };
    render();
  });
  li.querySelector(".mark").addEventListener("click", () => {
    read.has(link) ? read.delete(link) : read.add(link);
    render();
  });
}
toggle.addEventListener("click", () => { hideRead = !hideRead; render(); });
document.addEventListener("visibilitychange", render);  // drop expired stars in a tab left open
render();
"""


def summarize(html):
    """Turn a feed description into short plain text."""
    text = re.sub(r"</p>|<br[^>]*>", " ", html)
    text = unescape(re.sub(r"<[^>]+>", "", text))
    text = re.sub(r"The post .* appeared first on .*", "", text, flags=re.DOTALL)  # WordPress footer
    return textwrap.shorten(text, SUMMARY_LENGTH, placeholder="…")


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
            "summary": summarize(entry.get("summary", "")),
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


def limit_per_feed(articles):
    """Keep the first MAX_PER_FEED articles from each source."""
    seen, kept = Counter(), []
    for a in articles:
        seen[a["source"]] += 1
        if seen[a["source"]] <= MAX_PER_FEED:
            kept.append(a)
    return kept


def render_html(articles, now):
    items = "\n".join(
        f'<li data-link="{escape(a["link"])}"><div><a href="{escape(a["link"])}">{escape(a["title"])}</a>'
        f'<small>{escape(a["source"])} · {a["date"].astimezone(DISPLAY_TZ):%b %d, %Y}</small>'
        + (f'<p>{escape(a["summary"])}</p>' if a["summary"] else "")
        + '</div><nav><button class="star"></button><button class="mark"></button></nav></li>'
        for a in articles
    )
    return PAGE.format(
        title=escape(SITE_TITLE),
        updated=f"{now.astimezone(DISPLAY_TZ):%b %d, %Y %H:%M %Z}",
        days=MAX_AGE_DAYS,
        star_hours=STAR_HOURS,
        script=SCRIPT,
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
        ET.SubElement(item, "description").text = escape(a["summary"])  # RSS descriptions are HTML
        ET.SubElement(item, "pubDate").text = format_datetime(a["date"])
    return ET.tostring(rss, encoding="utf-8", xml_declaration=True)


def main():
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=MAX_AGE_DAYS)
    feeds = json.loads(Path("feeds.json").read_text(encoding="utf-8"))
    articles = [a for a in fetch_all(feeds) if cutoff <= a["date"] <= now]
    articles.sort(key=lambda a: a["date"], reverse=True)
    articles = limit_per_feed(articles)

    OUTPUT_DIR.mkdir(exist_ok=True)
    (OUTPUT_DIR / "index.html").write_text(render_html(articles, now), encoding="utf-8")
    (OUTPUT_DIR / "rss.xml").write_bytes(render_rss(articles, now))
    print(f"Wrote {len(articles)} articles to {OUTPUT_DIR}/")


if __name__ == "__main__":
    main()
