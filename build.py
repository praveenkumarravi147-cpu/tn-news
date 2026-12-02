#!/usr/bin/env python3
"""Fetch RSS -> merge Tamil+English -> AI translate/overview/Mains notes (Gemini free tier) -> static site."""
import urllib.error, calendar, hashlib, html, json, os, re, socket, time, urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote, urlencode
import feedparser

socket.setdefaulttimeout(25)
ROOT = Path(__file__).parent
CFG = json.loads((ROOT / "feeds.json").read_text("utf-8"))
MAX_ITEMS, PER_SOURCE, MAX_AGE_DAYS = 50, 10, 3
MAX_NEW, BATCH = 60, 4            # AI: new items per run, items per request
MODEL = os.environ.get("GEMINI_MODEL") or "gemini-3.5-flash-lite"
KEY = os.environ.get("GEMINI_API_KEY", "").strip().strip("\"'").strip()
CACHE = ROOT / ".cache" / "analysis2.json"
FIELDS = ("te", "tt", "oe", "ot", "gs", "kp", "tn", "q", "cat", "bg", "kf", "dt", "dtt", "sd", "rel", "gk", "tp")


def gn(q):
    return {"name": "Google News", "google": True,
            "url": "https://news.google.com/rss/search?q=" + quote(q + " when:2d") + "&hl=en-IN&gl=IN&ceid=IN:en"}


EXTRA = {"analysis": [
    {"name": "The Hindu Editorial", "url": "https://www.thehindu.com/opinion/editorial/feeder/default.rss"},
    {"name": "The Hindu Op-Ed", "url": "https://www.thehindu.com/opinion/op-ed/feeder/default.rss"},
    {"name": "The Hindu Lead", "url": "https://www.thehindu.com/opinion/lead/feeder/default.rss"},
    gn("site:indianexpress.com explained"),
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


CATS = ("Polity & Governance | Economy | Environment & Ecology | Science & Tech | International Relations | "
        "Security & Defence | Social Issues | Schemes & Policies | Tamil Nadu | History & Culture | Awards & Persons | Sports | Entertainment | Miscellaneous")
PROMPT = """You are a current-affairs analyst for a UPSC/TNPSC Mains aspirant. For EACH item in the JSON list below return one object:
{"i": same id, "te": English headline, "tt": Tamil headline,
"cat": exactly ONE of [""" + CATS + """],
"oe": English Mains overview, 4-5 sentences (what happened, who, where, why it matters),
"ot": the same overview in Tamil,
"dt": array of exactly 3 English paragraphs (2-3 sentences each): (1) what happened and the key details, (2) who/what is involved, with the dates, numbers and places mentioned, and the background, (3) impact, issues raised and what to watch next,
"dtt": the same 3 paragraphs in Tamil,
"bg": 2 sentences of well-established background,
"kf": up to 4 short key facts useful for Prelims (names, places, schemes, numbers that appear in the item),
"gs": up to 2 strings like "GS2 · Polity & Governance",
"kp": 3 short English Mains points (issue, significance, way forward),
"tn": ONE English sentence on the Tamil Nadu angle, or "" if none,
"q": one possible Mains question in English,
"sd": ONLY if the item names a scheme, policy, law, mission, committee or institution: up to 6 short English strings giving its details (launch year/date, objective, nodal ministry/department, beneficiaries, funding/outlay, key features); otherwise [],
"rel": up to 5 strings "Name (year) - one line" for earlier or linked schemes, laws, events or reports connected to this item (include Tamil Nadu ones where relevant); otherwise [],
"gk": up to 4 static GK facts linked to the topic (articles, acts, places, institutions, firsts, records) useful for TNPSC,
"tp": 3-4 short English bullets on the TNPSC exam point of view: relevant paper/unit (Group 1/2/4 General Studies, Tamil Nadu administration, Tamil society and culture, current events), likely question types, and what to memorise,
"img": exact English Wikipedia article title of ONE place, person, organisation or scheme named in the item that would illustrate it, or ""}.
Category rule: use "Entertainment" for film/TV/music/celebrity news and "Miscellaneous" for anything with no value for UPSC/TNPSC preparation (routine crime, accidents, local events, routine match reports, gossip); give a syllabus category only to study-relevant news.
Rules: write in your OWN words (never copy sentences from "text"); translate headlines faithfully; use only facts present in title/snippet/text for what happened;
never invent numbers, names or quotes; if little information is given say details are limited. Background, sd, rel and gk must be well-established facts only; omit anything you are unsure of and never guess dates, amounts or names.
Return ONLY a JSON array.
ITEMS:
"""


def page_text(url):
    if "news.google.com" in url:
        return ""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=15) as r:
            raw = r.read(600000).decode("utf-8", "ignore")
        raw = re.sub(r"(?is)<(script|style|nav|footer|header)[^>]*>.*?</\1>", "", raw)
        paras = [clean(p, 600) for p in re.findall(r"(?is)<p[^>]*>(.*?)</p>", raw)]
        return " ".join(p for p in paras if len(p) > 60)[:4000]
    except Exception:
        return ""


def wiki_image(term):
    if not term:
        return None
    try:
        q = urlencode({"action": "query", "generator": "search", "gsrsearch": term, "gsrlimit": 1, "prop": "pageimages|info",
                       "piprop": "thumbnail", "pithumbsize": 640, "inprop": "url", "format": "json"})
        req = urllib.request.Request("https://en.wikipedia.org/w/api.php?" + q,
                                     headers={"User-Agent": "tn-news-study-site/1.0"})
        with urllib.request.urlopen(req, timeout=15) as r:
            for p in json.load(r).get("query", {}).get("pages", {}).values():
                if p.get("thumbnail"):
                    return [p["thumbnail"]["source"], p.get("fullurl", "")]
    except Exception:
        pass
    return None


def salvage(txt):
    """Keep every complete object from a cut-off or slightly broken JSON array."""
    out, dec, i = [], json.JSONDecoder(), txt.find("[") + 1
    while i < len(txt):
        while i < len(txt) and txt[i] in " \n\r\t,":
            i += 1
        try:
            obj, i = dec.raw_decode(txt, i)
        except ValueError:
            break
        out.append(obj)
    print("AI: partial reply, salvaged", len(out), "items")
    return out


def ask(items):
    rows = [{"i": i["id"], "title": i["t"], "snippet": i["d"], "source": i["s"], "text": i.get("x", "")} for i in items]
    body = json.dumps({"contents": [{"parts": [{"text": PROMPT + json.dumps(rows, ensure_ascii=False)}]}],
                       "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2, "maxOutputTokens": 16384}}).encode()
    req = urllib.request.Request(
        f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent", body,
        {"Content-Type": "application/json", "x-goog-api-key": KEY})
    try:
        with urllib.request.urlopen(req, timeout=150) as r:
            txt = json.load(r)["candidates"][0]["content"]["parts"][0]["text"]
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code} (model={MODEL}, key_len={len(KEY)}): " + e.read().decode("utf-8", "ignore")[:400])
    txt = re.sub(r"^```(?:json)?|```$", "", txt.strip()).strip()
    try:
        return json.loads(txt)
    except ValueError:
        return salvage(txt)


def enrich(data, cache):
    todo = sorted((i for s in data.values() for i in s if "tp" not in cache.get(i["id"], {})), key=lambda i: -i["ts"])[:MAX_NEW]
    print("AI: new items to analyse =", len(todo))
    for k in range(0, len(todo), BATCH):
        batch = todo[k:k + BATCH]
        with ThreadPoolExecutor(8) as ex:
            for i, t in zip(batch, ex.map(lambda i: page_text(i["u"]), batch)):
                i["x"] = t
        try:
            for r in ask(batch):
                if isinstance(r, dict) and r.get("i"):
                    e = {f: r[f] for f in FIELDS if f in r}
                    im = wiki_image(r.get("img"))
                    if im:
                        e["im"] = im
                    cache[r["i"]] = e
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
            i.pop("x", None)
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
