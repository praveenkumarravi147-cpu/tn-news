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
MAX_ITEMS, PER_SOURCE, MAX_AGE_DAYS = 80, 15, 4
MAX_NEW, BATCH = 80, 2            # Detailed AI notes; smaller batches preserve output completeness
MAX_RESEARCH_PER_RUN = 12         # Process a cost-controlled queue; remaining stories are handled by later scheduled builds
MODEL = os.environ.get("GEMINI_MODEL") or "gemini-3.5-flash-lite"
KEY = os.environ.get("GEMINI_API_KEY", "").strip().strip("\"'").strip()
OPENAI_KEY = os.environ.get("OPENAI_API_KEY", "").strip().strip("\"'").strip()
OPENAI_MODEL = os.environ.get("OPENAI_MODEL") or "gpt-5.4"
CACHE = ROOT / ".cache" / "analysis4_portal_v2.json"
FIELDS = ("te", "tt", "oe", "ot", "tn", "cat", "bg", "dt", "dtt", "sd", "rel", "gk", "fc", "research", "research_sources")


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
PROMPT = """You are a rigorous UPSC and TNPSC current-affairs researcher and teacher. Analyse EVERY supplied news item separately. Produce comprehensive, exam-oriented notes, not a brief summary. Use only facts supported by the headline, snippet and fetched article text for the current event. Clearly label established static background separately from claims in the current report. Never invent facts. If article text is unavailable or insufficient, explicitly say so and do not pretend the story has been fully verified.
Return one JSON object per item with this exact schema:
{"i": same id, "te": accurate English headline, "tt": faithful Tamil headline,
"cat": exactly ONE of [""" + CATS + """],
"oe": English overview of 5-7 informative sentences, "ot": complete Tamil translation of the overview,
"dt": array of 8 substantial English paragraphs, in this order: (1) precise event summary and what changed, (2) chronology with dates and sequence, (3) people/ministries/organisations/places involved and their roles, (4) all important figures, provisions, targets, deadlines and geography stated in the source, (5) background and historical/constitutional/scientific/economic context, (6) causes and drivers, (7) impact on India and relevant sectors/groups, (8) significance, criticism/concerns, implementation challenges and likely next steps. Each paragraph should normally contain 4-6 sentences; do not pad when source information is limited.
"dtt": full Tamil translation of all 8 paragraphs, preserving names, dates and figures,
"sd": array of up to 10 detailed strings for every named scheme/policy/law/mission/committee/institution: full name and abbreviation, launch/enactment year (only if certain), objective, ministry/department, legal basis, beneficiaries, eligibility, funding/cost (only if supported/known), implementation, key features and latest change. If none, [],
"rel": array of up to 10 entries. Each entry: "Name (year/date) — what happened, key facts, and the precise connection to this story". Include relevant previous developments, Supreme Court judgments, Acts, constitutional provisions, government reports, international agreements and Tamil Nadu precedents/current developments. Do not fabricate recent stories; distinguish historical/static links from current news,
"gk": array of 12-15 useful static-GK entries for competitive exams, each with a clear fact and its exam relevance. Cover relevant geography, rivers/tributaries, districts, ports, institutions/headquarters, constitutional articles/schedules, Acts, historical events/dates, personalities, science/technology concepts, biodiversity/protected areas, economy and reports as appropriate. Include Tamil Nadu-specific static GK wherever there is a meaningful connection. Do not force irrelevant facts; no uncertain facts,
"bg": 4-6 sentences of reliable background explaining the wider issue,
"fc": array of 4-6 fact-check / exam-caution entries: what the source establishes, what needs official verification, likely misleading interpretations, distinction between proposal/approval/notification/implementation, and common exam traps,
"tn": 3-5 substantial English sentences explaining the Tamil Nadu angle. Explain direct impact, state government/department role, relevant districts/industries/communities, state schemes/institutions/history and TNPSC relevance. If no genuine connection, say "No direct Tamil Nadu-specific angle identified" rather than inventing one,
"img": exact English Wikipedia article title of ONE named person/place/organisation/scheme to illustrate it, or ""}.

Tamil Nadu coverage rule: Always investigate whether the issue has a genuine Tamil Nadu connection, even for national/international stories (federal relations, funding, agriculture, fisheries, environment, education, health, industry, transport, language, culture, disaster management). State clearly when there is no direct connection.
Exam focus: prioritise UPSC Prelims facts, Mains dimensions, and TNPSC Group I/II/IV useful facts. Define technical terms and abbreviations on first use. Preserve exact dates/numbers only when supplied or reliably established. For facts outside the article, use stable, widely established knowledge and phrase cautiously; do not claim it is a new development.
Category rule: use "Entertainment" for film/TV/music/celebrity news and "Miscellaneous" only when genuinely irrelevant to competitive exams. Do not discard such news; still accurately summarise it. Routine crime/accidents can be Miscellaneous unless there is a significant policy, legal, governance or social-issue angle.
Return ONLY a valid JSON array. No markdown fences or commentary. Ensure every item has every schema key, even if an array is empty.
ITEMS:
"""


def page_text(url):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=15) as r:
            raw = r.read(600000).decode("utf-8", "ignore")
        raw = re.sub(r"(?is)<(script|style|nav|footer|header)[^>]*>.*?</\1>", "", raw)
        paras = [clean(p, 900) for p in re.findall(r"(?is)<p[^>]*>(.*?)</p>", raw)]
        return " ".join(p for p in paras if len(p) > 60)[:9000]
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
    rows = [{"i": i["id"], "title": i["t"], "snippet": i["d"], "source": i["s"], "text": i.get("x", ""), "published": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(i["ts"])), "url": i["u"]} for i in items]
    body = json.dumps({"contents": [{"parts": [{"text": PROMPT + json.dumps(rows, ensure_ascii=False)}]}],
                       "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2, "maxOutputTokens": 24576}}).encode()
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


def openai_web_research(item):
    """Use ChatGPT + live web search to create a per-article research panel with source links."""
    if not OPENAI_KEY:
        return None
    prompt = f"""You are a web-research assistant for UPSC and TNPSC preparation. Research ONLY this specific news story and its direct connections. Search the live web, prioritising official/primary sources (PIB, ministries, Parliament, Supreme Court, government departments, reports, UN/international bodies) and reputable news outlets.
NEWS HEADLINE: {item['t']}
PUBLISHED: {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(item['ts']))}
PUBLISHER: {item['s']}
ORIGINAL ARTICLE URL: {item['u']}
ARTICLE EXTRACT: {item.get('x') or item.get('d') or 'Not available'}

Return a detailed, readable research brief with these headings:
1. What happened — corroborated update and key facts
2. What other reliable sources report — compare coverage and identify any differing details
3. Background and chronology — relevant earlier developments
4. India / national implications
5. Tamil Nadu connection — specific state impact, institutions, districts, schemes or clearly say no direct connection
6. UPSC / TNPSC relevance — syllabus themes and why it matters
7. Related static GK — 8-12 precise facts, with care over dates and constitutional/legal references
8. What to watch / facts requiring official confirmation

Use clear dates. Distinguish confirmed facts, analysis and uncertainty. Do not invent details or citations. Include source URLs in the response where possible. Answer in concise but substantive exam-focused English; add Tamil terms/names where useful."""
    payload = {"model": OPENAI_MODEL, "tools": [{"type": "web_search", "search_context_size": "high"}], "tool_choice": "required", "reasoning": {"effort": "medium"}, "input": prompt, "include": ["web_search_call.action.sources"]}
    req = urllib.request.Request("https://api.openai.com/v1/responses", json.dumps(payload).encode("utf-8"),
                                 {"Content-Type": "application/json", "Authorization": "Bearer " + OPENAI_KEY})
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            data = json.load(r)
        text_out = data.get("output_text", "")
        sources, seen = [], set()
        for block in data.get("output", []):
            if block.get("type") == "web_search_call":
                action = block.get("action") or {}
                for src in action.get("sources", []):
                    url = src.get("url")
                    if url and url not in seen:
                        seen.add(url)
                        sources.append({"title": src.get("title") or url, "url": url})
        # Some API response variants expose text only inside output message content.
        if not text_out:
            parts = []
            for block in data.get("output", []):
                if block.get("type") == "message":
                    for part in block.get("content", []):
                        if part.get("type") == "output_text":
                            parts.append(part.get("text", ""))
            text_out = "\n\n".join(parts)
        if not text_out.strip():
            raise RuntimeError("OpenAI research returned no text")
        return {"research": text_out.strip(), "research_sources": sources}
    except urllib.error.HTTPError as e:
        print("ChatGPT web research failed:", e.code, e.read().decode("utf-8", "ignore")[:300])
    except Exception as e:
        print("ChatGPT web research failed:", e)
    return None


def toks(t):
    return {w for w in re.split(r"[\s\-–—:;,.!?()'\"‘’“”|/]+", t.lower()) if len(w) > 3}


def link_related(data):
    """Cross-check: other outlets' recent headlines on the same story (same language)."""
    uniq = {i["id"]: i for s in data.values() for i in s}
    tk = {k: toks(v["t"]) for k, v in uniq.items()}
    rc = {}
    for k, i in uniq.items():
        hits = [j for k2, j in uniq.items()
                if k2 != k and j["l"] == i["l"] and tk[k] and tk[k2] and len(tk[k] & tk[k2]) / len(tk[k] | tk[k2]) >= 0.4]
        rc[k] = [[j["s"], j["t"], j["ts"]] for j in sorted(hits, key=lambda x: -x["ts"])[:4]]
    for s in data.values():
        for i in s:
            i["rc"] = rc.get(i["id"], [])


def enrich(data, cache):
    todo = sorted((i for s in data.values() for i in s if "dt" not in cache.get(i["id"], {})), key=lambda i: -i["ts"])[:MAX_NEW]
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


def run_chatgpt_research(data, cache):
    """Run article-specific OpenAI web research independently of Gemini notes."""
    if not OPENAI_KEY:
        print("No OPENAI_API_KEY: ChatGPT web research is not enabled")
        return
    all_by_id = {i["id"]: i for section in data.values() for i in section}
    research_todo = sorted(
        (i for i in all_by_id.values() if not cache.get(i["id"], {}).get("research")),
        key=lambda i: -i["ts"]
    )[:MAX_RESEARCH_PER_RUN]
    print("ChatGPT live web research queued this run =", len(research_todo))
    for item in research_todo:
        item["x"] = page_text(item["u"])
        research = openai_web_research(item)
        if research:
            cache.setdefault(item["id"], {}).update(research)
        # Continue to the next article even if one story fails; failed stories retry next build.
        time.sleep(2)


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
    # Important: run research even when GEMINI_API_KEY is absent.
    run_chatgpt_research(data, cache)
    live = {i["id"] for s in data.values() for i in s}
    for s in data.values():
        for i in s:
            i.pop("x", None)
            i.update(cache.get(i["id"], {}))
            for k in ("kf", "kp", "gs", "tp", "q"):
                i.pop(k, None)
    link_related(data)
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
