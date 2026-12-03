#!/usr/bin/env python3
"""TN Current Affairs Portal 2.3: RSS + OpenAI-only study research with a durable retry queue."""
import urllib.error, calendar, hashlib, html, json, os, re, socket, time, urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote, urlencode
import feedparser

socket.setdefaulttimeout(25)
ROOT = Path(__file__).parent
CFG = json.loads((ROOT / "feeds.json").read_text("utf-8"))
MAX_ITEMS, PER_SOURCE, MAX_AGE_DAYS = 80, 15, 4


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

# Free-budget defaults: one story per run, short source extract, compact output.
# A failed billing/quota request is paused for 7 days rather than retried every 15-minute workflow.
OPENAI_MAX_PER_RUN = max(1, min(1, int(os.environ.get("OPENAI_MAX_PER_RUN", "1"))))
OPENAI_API_ENABLED = os.environ.get("OPENAI_API_ENABLED", "0").lower() in {"1", "true", "yes"}
CACHE_DAYS = 30
OPENAI_MODEL = os.environ.get("OPENAI_MODEL", "gpt-5.4")
OPENAI_KEY = os.environ.get("OPENAI_API_KEY", "").strip().strip("\"'").strip()
CACHE = ROOT / ".cache" / "analysis4_portal_v2.json"  # retain the existing cache across upgrades
FIELDS = ("te", "tt", "oe", "ot", "tn", "cat", "bg", "dt", "dtt", "sd", "rel", "gk", "fc", "research", "research_sources")

PROMPT = """You are an accurate UPSC and TNPSC current-affairs teacher. Research the supplied single news item using live web search. Prefer official primary sources (government departments, PIB, Parliament, courts, regulators, reports) and reputable news outlets. Never invent facts or sources. Clearly distinguish confirmed facts, context and uncertainty. If the article extract is thin, say details are limited.
Return ONLY one valid JSON object with keys:
{"te":"accurate English headline","tt":"faithful Tamil headline","cat":"one syllabus category","oe":"English overview, 3-4 sentences","ot":"Tamil translation of overview","dt":["5 detailed English paragraphs: event; chronology; actors and roles; background; implications and next steps"],"dtt":["faithful Tamil versions of the detailed paragraphs"],"sd":["up to 6 useful facts on named schemes/laws/institutions; empty if none"],"rel":["up to 6 relevant previous developments, judgments, Acts, reports or related news; include dates only when certain"],"gk":["8-10 relevant static GK facts for UPSC/TNPSC; include Tamil Nadu facts when genuinely relevant"],"bg":"2-4 sentences of established background","fc":["3-5 verification cautions and common exam traps"],"tn":"2-4 sentences on the real Tamil Nadu angle, or clearly say no direct TN-specific angle identified","research":"a detailed, exam-focused research brief with headings: what happened; corroboration/other coverage; chronology/background; India implications; Tamil Nadu angle; UPSC/TNPSC relevance; static GK; what to watch. Include source names and dates in the text.","img":"one named person/place/institution/scheme for an optional image, or empty"}
Use only one category from: """ + CATS + """.
For Entertainment and Miscellaneous stories still summarise accurately, but do not force syllabus links. Tamil Nadu angle must be evidence-based; say no direct connection when appropriate. Avoid unsupported numbers, dates, quotes and legal claims. Keep research substantial but concise enough for mobile reading. Do not output markdown fences.
NEWS ITEM:
"""


def page_text(url):
    if "news.google.com" in url:
        return ""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; TNCurrentAffairs/2.3)"})
        with urllib.request.urlopen(req, timeout=12) as r:
            raw = r.read(250000).decode("utf-8", "ignore")
        raw = re.sub(r"(?is)<(script|style|nav|footer|header)[^>]*>.*?</\1>", "", raw)
        paras = [clean(p, 700) for p in re.findall(r"(?is)<p[^>]*>(.*?)</p>", raw)]
        return " ".join(p for p in paras if len(p) > 50)[:3500]
    except Exception:
        return ""


def wiki_image(term):
    if not term:
        return None
    try:
        q = urlencode({"action": "query", "generator": "search", "gsrsearch": term, "gsrlimit": 1, "prop": "pageimages|info",
                       "piprop": "thumbnail", "pithumbsize": 640, "inprop": "url", "format": "json"})
        req = urllib.request.Request("https://en.wikipedia.org/w/api.php?" + q,
                                     headers={"User-Agent": "tn-news-study-site/2.3"})
        with urllib.request.urlopen(req, timeout=10) as r:
            for p in json.load(r).get("query", {}).get("pages", {}).values():
                if p.get("thumbnail"):
                    return [p["thumbnail"]["source"], p.get("fullurl", "")]
    except Exception:
        pass
    return None


def extract_output_text(data):
    if data.get("output_text"):
        return data["output_text"]
    parts = []
    for block in data.get("output", []):
        if block.get("type") == "message":
            for part in block.get("content", []):
                if part.get("type") == "output_text":
                    parts.append(part.get("text", ""))
    return "\n".join(parts)


def extract_sources(data):
    sources, seen = [], set()
    for block in data.get("output", []):
        if block.get("type") == "web_search_call":
            for item in (block.get("action") or {}).get("sources", []):
                url = item.get("url")
                if url and url not in seen:
                    seen.add(url)
                    sources.append({"title": item.get("title") or url, "url": url})
    return sources[:12]


def parse_json_object(text):
    text = re.sub(r"^```(?:json)?|```$", "", (text or "").strip()).strip()
    try:
        value = json.loads(text)
        if isinstance(value, list):
            return value[0] if value and isinstance(value[0], dict) else None
        return value if isinstance(value, dict) else None
    except Exception:
        a, b = text.find("{"), text.rfind("}")
        if a >= 0 and b > a:
            try:
                return json.loads(text[a:b+1])
            except Exception:
                return None
    return None


def openai_study_research(item):
    """One OpenAI web-search request creates notes + research together for this story."""
    row = {"headline": item["t"], "publisher": item["s"], "published_utc": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(item["ts"])),
           "article_url": item["u"], "feed_summary": item.get("d", ""), "article_extract": item.get("x", "")}
    payload = {"model": OPENAI_MODEL, "tools": [{"type": "web_search", "search_context_size": "medium"}],
               "tool_choice": "required", "reasoning": {"effort": "low"},
               "max_output_tokens": 5200, "input": PROMPT + json.dumps(row, ensure_ascii=False),
               "include": ["web_search_call.action.sources"]}
    req = urllib.request.Request("https://api.openai.com/v1/responses", json.dumps(payload).encode("utf-8"),
                                 {"Content-Type": "application/json", "Authorization": "Bearer " + OPENAI_KEY})
    try:
        with urllib.request.urlopen(req, timeout=150) as r:
            data = json.load(r)
        text_out = extract_output_text(data)
        if not text_out.strip():
            raise RuntimeError("OpenAI returned no text")
        result = parse_json_object(text_out)
        if not result:
            # Preserve usable research even if structured JSON was malformed.
            result = {"research": text_out.strip()}
        result["research_sources"] = extract_sources(data)
        return result
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "ignore")[:1200]
        try:
            detail = json.loads(raw).get("error", {})
        except Exception:
            detail = {}
        code = detail.get("code") or detail.get("type") or "http_error"
        message = detail.get("message") or raw or str(e)
        raise OpenAIRequestError(e.code, code, message)


class OpenAIRequestError(Exception):
    def __init__(self, status, code, message):
        self.status, self.code, self.message = status, code, message
        super().__init__(f"OpenAI HTTP {status} [{code}]: {message[:350]}")


def retry_delay(err, attempts):
    code = (err.code or "").lower()
    # Billing/empty balance is not a transient rate limit. Pause to avoid burning workflow calls.
    if code in {"credit_balance_exhausted", "insufficient_quota", "billing_hard_limit_reached", "billing_not_active"}:
        return 7 * 86400, "blocked_billing"
    if err.status in (401, 403) or code in {"invalid_api_key", "project_not_found"}:
        return 7 * 86400, "blocked_config"
    if err.status == 429:
        return min(6 * 3600, 15 * 60 * (2 ** min(attempts, 4))), "retry_wait"
    if err.status in (500, 502, 503, 504) or err.status == 408:
        return min(12 * 3600, 30 * 60 * (2 ** min(attempts, 4))), "retry_wait"
    return 24 * 3600, "retry_wait"


def run_openai_queue(data, cache):
    """Durable per-story queue with a global billing circuit-breaker and exponential retry."""
    if not OPENAI_API_ENABLED:
        print("FREE MODE: OpenAI API calls disabled to enforce ₹0 budget; use each story’s ChatGPT link for manual research")
        for section in data.values():
            for item in section:
                if not cache.get(item["id"], {}).get("research"):
                    item["research_status"] = "free_mode"
        return
    if not OPENAI_KEY:
        print("OPENAI_API_KEY missing: no API calls made; ChatGPT article links remain available in the portal")
        return
    now = int(time.time())
    global_state = cache.setdefault("__openai_global__", {})
    fingerprint = hashlib.sha256(OPENAI_KEY.encode()).hexdigest()[:12]
    if global_state.get("key_fingerprint") != fingerprint:
        global_state.clear()  # a rotated/replaced key gets a fresh attempt window
        global_state["key_fingerprint"] = fingerprint
    force = os.environ.get("OPENAI_FORCE_RETRY", "").lower() in {"1", "true", "yes"}
    if not force and int(global_state.get("blocked_until", 0) or 0) > now:
        wait_h = max(1, (int(global_state["blocked_until"]) - now) // 3600)
        print(f"OpenAI global pause active; no API calls made; retry window in about {wait_h} hours")
        return
    utc_day = time.strftime("%Y-%m-%d", time.gmtime(now))
    if not force and global_state.get("last_attempt_day") == utc_day:
        print("OpenAI daily free-budget cap reached (1 request/day); remaining stories stay queued")
        return

    all_items = {i["id"]: i for section in data.values() for i in section}
    due = []
    for ident, item in all_items.items():
        state = cache.get(ident, {})
        if state.get("research"):
            continue
        if not force and int(state.get("research_next_retry", 0) or 0) > now:
            continue
        due.append(item)
    due.sort(key=lambda x: -x["ts"])
    todo = due[:OPENAI_MAX_PER_RUN]
    print(f"OpenAI queue: {len(due)} due; processing {len(todo)} this run (limit {OPENAI_MAX_PER_RUN})")
    for item in todo:
        ident = item["id"]
        state = cache.setdefault(ident, {})
        attempts = int(state.get("research_attempts", 0)) + 1
        try:
            global_state["last_attempt_day"] = utc_day
            item["x"] = page_text(item["u"])
            result = openai_study_research(item)
            for field in FIELDS:
                if field in result:
                    state[field] = result[field]
            if not state.get("research"):
                raise RuntimeError("OpenAI response did not contain a research brief")
            state.update({"research_status": "complete", "research_attempts": attempts,
                          "research_completed_at": now, "research_next_retry": 0})
            state.pop("research_error", None)
            global_state["blocked_until"] = 0
            im = wiki_image(result.get("img"))
            if im:
                state["im"] = im
            print("OpenAI research saved:", ident)
        except OpenAIRequestError as err:
            delay, status = retry_delay(err, attempts)
            state.update({"research_status": status, "research_attempts": attempts,
                          "research_next_retry": now + delay,
                          "research_error": f"{err.code}: {err.message[:220]}"})
            # Billing/key errors block the whole queue, not just this one story.
            if status in {"blocked_billing", "blocked_config"}:
                global_state.update({"blocked_until": now + delay, "status": status,
                                     "last_error": err.code, "key_fingerprint": fingerprint})
            elif err.status == 429:
                global_state["blocked_until"] = now + min(delay, 3600)
            print("OpenAI research deferred:", ident, status, "retry in", delay // 3600, "hours", "reason:", err.code)
        except Exception as err:
            delay = min(12 * 3600, 30 * 60 * (2 ** min(attempts, 4)))
            state.update({"research_status": "retry_wait", "research_attempts": attempts,
                          "research_next_retry": now + delay, "research_error": str(err)[:220]})
            print("OpenAI research failed; queued for retry:", ident, str(err)[:220])
        finally:
            item.pop("x", None)
        # At most one API request per build by default; no rapid retry loop.


def toks(t):
    return {w for w in re.split(r"[\s\-–—:;,.!?()'\"‘’“”|/]+", t.lower()) if len(w) > 3}


def link_related(data):
    """Cross-check: other outlets' recent headlines on the same story (same language)."""
    uniq = {i["id"]: i for s in data.values() for i in s}
    tk = {k: toks(v["t"]) for k, v in uniq.items()}
    rc, tr = {}, {}
    for k, i in uniq.items():
        hits = [j for k2, j in uniq.items()
                if k2 != k and j["l"] == i["l"] and tk[k] and tk[k2] and len(tk[k] & tk[k2]) / len(tk[k] | tk[k2]) >= 0.4]
        rc[k] = [[j["s"], j["t"], j["ts"]] for j in sorted(hits, key=lambda x: -x["ts"])[:4]]
        tr[k] = len({j["s"] for j in hits})
    for s in data.values():
        for i in s:
            i["rc"] = rc.get(i["id"], [])
            i["tr"] = tr.get(i["id"], 0)


def main():
    sections = {}
    for lang in CFG.values():
        for section, feeds in lang.items():
            sections.setdefault(section, []).extend(feeds)
    for section, feeds in EXTRA.items():
        sections.setdefault(section, []).extend(feeds)
    data = {section: build_section(feeds) for section, feeds in sections.items()}
    cache = json.loads(CACHE.read_text("utf-8")) if CACHE.exists() else {}

    # OpenAI only. No Gemini calls and no hidden fallback to a paid provider.
    run_openai_queue(data, cache)

    now = int(time.time())
    live = {item["id"] for section in data.values() for item in section}
    for section in data.values():
        for item in section:
            item.update(cache.get(item["id"], {}))
            if not OPENAI_API_ENABLED and not item.get("research"):
                item["research_status"] = "free_mode"
            # Internal queue metadata is exposed only as safe status fields for the UI.
            for key in ("research_attempts", "research_next_retry", "research_error", "research_completed_at"):
                item.pop(key, None)
    link_related(data)
    CACHE.parent.mkdir(exist_ok=True)
    # Keep recent cache entries even if a story temporarily falls outside the RSS window.
    kept = {key: value for key, value in cache.items()
            if key.startswith("__") or int(value.get("research_completed_at", now) or now) >= now - CACHE_DAYS * 86400 or key in live}
    CACHE.write_text(json.dumps(kept, ensure_ascii=False), "utf-8")
    out_data = {"updated": now, "items": data, "ai_provider": "OpenAI", "ai_mode": "free-budget-safe", "portal_version": "2.3", "openai_api_enabled": OPENAI_API_ENABLED}
    payload = json.dumps(out_data, ensure_ascii=False).replace("</", "<\\/")
    page = (ROOT / "template.html").read_text("utf-8").replace("__DATA__", payload)
    out = ROOT / "public"
    out.mkdir(exist_ok=True)
    (out / "index.html").write_text(page, "utf-8")
    (out / "data.json").write_text(json.dumps(out_data, ensure_ascii=False), "utf-8")
    print("TN Current Affairs Portal v2.3 built", sum(len(v) for v in data.values()), "items;")
    print("Built", sum(len(v) for v in data.values()), "items;",
          sum(1 for section in data.values() for item in section if item.get("research")), "OpenAI researched")


if __name__ == "__main__":
    main()
