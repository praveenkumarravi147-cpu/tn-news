#!/usr/bin/env python3
"""Fetch RSS feeds -> dedupe -> write public/index.html (static, bilingual)."""
import calendar, html, json, re, socket, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import feedparser

socket.setdefaulttimeout(20)
ROOT = Path(__file__).parent
CFG = json.loads((ROOT / "feeds.json").read_text("utf-8"))
MAX_ITEMS, PER_SOURCE, MAX_AGE_DAYS = 100, 10, 3


def clean(text, limit=220):
    text = re.sub(r"<[^>]+>", " ", html.unescape(text or ""))
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "…"


def fetch(feed):
    items = []
    try:
        d = feedparser.parse(feed["url"], agent="Mozilla/5.0 (personal news aggregator)")
        for e in d.entries[:30]:
            title = clean(e.get("title"), 200)
            link = e.get("link")
            if not title or not link:
                continue
            source, summary = feed["name"], clean(e.get("summary"))
            if feed.get("google"):  # Google News titles end with " - Publisher"
                if " - " in title:
                    title, source = title.rsplit(" - ", 1)
                summary = ""
            st = e.get("published_parsed") or e.get("updated_parsed")
            ts = calendar.timegm(st) if st else int(time.time())
            items.append({"t": title, "u": link, "s": source, "d": summary, "ts": ts})
    except Exception as ex:
        print("FEED FAILED:", feed["url"], ex)
    print(f"{len(items):3d} items <- {feed['url'][:80]}")
    return items


def norm(t):
    return re.sub(r"\W+", "", t.lower())[:60]


def build_section(feeds):
    with ThreadPoolExecutor(8) as ex:
        allitems = [i for batch in ex.map(fetch, feeds) for i in batch]
    cutoff = time.time() - MAX_AGE_DAYS * 86400
    allitems = [i for i in allitems if i["ts"] >= cutoff]
    allitems.sort(key=lambda i: i["ts"], reverse=True)
    seen, per, out = set(), {}, []
    for i in allitems:
        k = norm(i["t"])
        if k in seen or per.get(i["s"], 0) >= PER_SOURCE:
            continue
        seen.add(k)
        per[i["s"]] = per.get(i["s"], 0) + 1
        out.append(i)
    return out[:MAX_ITEMS]


def main():
    data = {lang: {sec: build_section(feeds) for sec, feeds in secs.items()}
            for lang, secs in CFG.items()}
    data["updated"] = int(time.time())
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    page = (ROOT / "template.html").read_text("utf-8").replace("__DATA__", payload)
    out = ROOT / "public"
    out.mkdir(exist_ok=True)
    (out / "index.html").write_text(page, "utf-8")
    (out / "data.json").write_text(json.dumps(data, ensure_ascii=False), "utf-8")
    print("Built", sum(len(v) for l in CFG for v in data[l].values()), "items")


if __name__ == "__main__":
    main()
