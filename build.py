#!/usr/bin/env python3
"""Fetch RSS -> merge Tamil+English -> AI translate/overview/Mains notes (Gemini free tier) -> static site."""
import calendar, hashlib, html, json, os, re, socket, time, urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote
import feedparser

socket.setdefaulttimeout(25)
ROOT = Path(__file__).parent
CFG = json.loads((ROOT / "feeds.json").read_text("utf-8"))
MAX_ITEMS, PER_SOURCE, MAX_AGE_DAYS = 50, 10, 3
MAX_NEW, BATCH = 100, 20            # AI: new items per run, items per request
MODEL = os.environ.get("GEMINI_MODEL") or "gemini-3.5-flash-lite"
KEY = os.environ.get("GEMINI_API_KEY", "")
CACHE = ROOT / ".cache" / "analysis.json"
FIELDS = ("te", "tt", "oe", "ot", "gs", "kp", "tn", "q")


def gn(q):
    return {"name": "Google News", "google": True,
            "url": "https://news.google.com/rss/search?q=" + quote(q + " when:2d") + "&hl=en-IN&gl=IN&ceid=IN:en"}


EXTRA = {"analysis": [
    {"name": "The Hindu Editorial", "url": "https://www.thehindu.com/opinion/editorial/feeder/default.rss"},
    {"name": "The Hindu Op-Ed", "url": "https://www.thehindu.com/opinion/op-ed/feeder/default.rss"},
    {"name": "The Hindu Lead", "url": "https://www.thehindu.com/opinion/lead/feeder/default.rss"},
    {"name": "Indian Express Explained", "url": "https://indianexpress.com/section/explained/feed/"},
    gn("site:pib.gov.in"),
]}


def clean(text, limit=300):
    text = re.sub(r"<[^>]+>", " ", html.unescape(text or ""))
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "…"


def norm(t):
    return re.sub(r"\W+", "", t.lower())[:60]


def fetch(feed):
    items = []
    try:
        d = feedparser.parse(feed["url"], agent="Mozilla/5.0 (personal news aggregator)")
        for e in d.entries[:30]:
            title, link = clean(e.get("title"), 200), e.get("link")
            if not title or not link:
                continue
            source, summary = feed["name"], clean(e.get("summary"))
            if feed.get("google"):
                if " - " in title:
                    title, source = title.rsplit(" - ", 1)
                summary = ""
            st = e.get("published_parsed") or e.get("updated_parsed")
            items.append({"id": hashlib.sha1(norm(title).encode()).hexdigest()[:10], "t": title, "u": link,
                          "s": source, "d": summary, "ts": calendar.timegm(st) if st else int(time.time()),
                          "l": "ta" if re.search(r"[\u0b80-\u0bff]", title) else "en"})
    except Exception as ex:
        print("FEED FAILED:", feed["url"], ex)
    print(f"{len(items):3d} <- {feed['url'][:70]}")
    return items


def build_section(feeds):
    with ThreadPoolExecutor(8) as ex:
        allitems = [i for b in ex.map(fetch, feeds) for i in b]
    cutoff = time.time() - MAX_AGE_DAYS * 86400
    allitems = sorted((i for i in allitems if i["ts"] >= cutoff), key=lambda i: i["ts"], reverse=True)
    seen, per, out = set(), {}, []
    for i in allitems:
        k = norm(i["t"])
        if k in seen or per.get(i["s"], 0) >= PER_SOURCE:
            continue
        seen.add(k)
        per[i["s"]] = per.get(i["s"], 0) + 1
        out.append(i)
    return out[:MAX_ITEMS]


PROMPT = """You help a UPSC/TNPSC Mains aspirant. For EACH news item in the JSON list below return one object:
{"i": same id, "te": English headline, "tt": Tamil headline, "oe": English overview (2-3 sentences), "ot": same overview in Tamil,
"gs": up to 2 strings like "GS2 · Polity & Governance", "kp": 3 short English points for Mains (issue, significance, way forward/implication),
"tn": ONE English sentence on the Tamil Nadu angle, or "" if there is none,
"q": one possible Mains question in English}.
Rules: translate faithfully (a Tamil headline gets its English translation and vice versa). Use only facts present in the title/snippet for the overview;
never invent numbers, names or quotes; if little information is given, say details are limited. Background in "kp" must be well-established facts.
Return ONLY a JSON array.
ITEMS:
"""


def ask(items):
    rows = [{"i": i["id"], "title": i["t"], "snippet": i["d"], "source": i["s"]} for i in items]
    body = json.dumps({"contents": [{"parts": [{"text": PROMPT + json.dumps(rows, ensure_ascii=False)}]}],
                       "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2}}).encode()
    req = urllib.request.Request(
        f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent", body,
        {"Content-Type": "application/json", "x-goog-api-key": KEY})
    with urllib.request.urlopen(req, timeout=150) as r:
        txt = json.load(r)["candidates"][0]["content"]["parts"][0]["text"]
    return json.loads(re.sub(r"^```(?:json)?|```$", "", txt.strip()).strip())


def enrich(data, cache):
    todo = sorted((i for s in data.values() for i in s if i["id"] not in cache), key=lambda i: -i["ts"])[:MAX_NEW]
    print("AI: new items to analyse =", len(todo))
    for k in range(0, len(todo), BATCH):
        try:
            for r in ask(todo[k:k + BATCH]):
                if isinstance(r, dict) and r.get("i"):
                    cache[r["i"]] = {f: r[f] for f in FIELDS if f in r}
        except Exception as ex:
            print("AI stopped:", ex)
            break
        time.sleep(5)


def main():
    sections = {}
    for lang in CFG.values():
        for s, feeds in lang.items():
            sections.setdefault(s, []).extend(feeds)
    for s, feeds in EXTRA.items():
        sections.setdefault(s, []).extend(feeds)
    data = {s: build_section(f) for s, f in sections.items()}
    cache = json.loads(CACHE.read_text("utf-8")) if CACHE.exists() else {}
    if KEY:
        enrich(data, cache)
    else:
        print("No GEMINI_API_KEY: translation/overview/Mains notes skipped")
    live = {i["id"] for s in data.values() for i in s}
    for s in data.values():
        for i in s:
            i.update(cache.get(i["id"], {}))
    CACHE.parent.mkdir(exist_ok=True)
    CACHE.write_text(json.dumps({k: v for k, v in cache.items() if k in live}, ensure_ascii=False), "utf-8")
    out_data = {"updated": int(time.time()), "items": data}
    payload = json.dumps(out_data, ensure_ascii=False).replace("</", "<\\/")
    page = (ROOT / "template.html").read_text("utf-8").replace("__DATA__", payload)
    out = ROOT / "public"
    out.mkdir(exist_ok=True)
    (out / "index.html").write_text(page, "utf-8")
    (out / "data.json").write_text(json.dumps(out_data, ensure_ascii=False), "utf-8")
    print("Built", sum(len(v) for v in data.values()), "items;", sum(1 for s in data.values() for i in s if "oe" in i), "analysed")


if __name__ == "__main__":
    main()
