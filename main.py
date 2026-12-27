import os, json, re, time, hashlib, html
from pathlib import Path
from urllib.parse import urlparse
import requests
import feedparser

ROOT = Path(__file__).resolve().parent
CONFIG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
STATE_PATH = ROOT / CONFIG["settings"].get("state_file", "data/seen.json")
STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
try:
    STATE = json.loads(STATE_PATH.read_text(encoding="utf-8"))
except Exception:
    STATE = {"seen": []}
SEEN_ORDER = list(dict.fromkeys(STATE.get("seen", [])))
SEEN = set(SEEN_ORDER)
SESSION = requests.Session()
SESSION.headers.update({"User-Agent": CONFIG["settings"].get("user_agent", "MultiverseRedditRelay/1.0")})

IMAGE_EXT = (".jpg", ".jpeg", ".png", ".gif", ".webp")
VIDEO_EXT = (".mp4", ".webm", ".mov", ".gifv")
IMAGE_HOSTS = ("i.redd.it", "i.imgur.com", "preview.redd.it")
VIDEO_HOSTS = ("v.redd.it", "redgifs.com", "gfycat.com", "youtube.com", "youtu.be")

def clean_html(value):
    value = re.sub(r"<(script|style).*?>.*?</\1>", " ", value or "", flags=re.I|re.S)
    value = re.sub(r"<[^>]+>", " ", value)
    return re.sub(r"\s+", " ", html.unescape(value)).strip()

def links_from_entry(entry):
    found = []
    for link in entry.get("links", []):
        href = link.get("href")
        if href: found.append(href)
    for key in ("link", "summary", "description", "content"):
        val = entry.get(key, "")
        if isinstance(val, list):
            val = " ".join(str(x.get("value", "")) for x in val if isinstance(x, dict))
        found.extend(re.findall(r"https?://[^\s\"'<>]+", str(val)))
    return list(dict.fromkeys(x.rstrip(").,]") for x in found))

def classify(entry, links):
    title = (entry.get("title", "") or "").lower()
    body = clean_html(entry.get("summary", "") or "")
    hay = (title + " " + body).lower()
    hosts = [urlparse(u).netloc.lower() for u in links]
    paths = [urlparse(u).path.lower() for u in links]
    if any(any(p.endswith(ext) for ext in IMAGE_EXT) for p in paths) or any(any(h.endswith(x) for x in IMAGE_HOSTS) for h in hosts):
        return "image"
    if any(any(p.endswith(ext) for ext in VIDEO_EXT) for p in paths) or any(any(x in h for x in VIDEO_HOSTS) for h in hosts):
        return "video"
    if any(w in hay for w in ("official announcement", "release date", "trailer", "new episode", "chapter", "update", "news")):
        return "news"
    if any(w in hay for w in ("discussion", "what do you think", "theory", "question", "who would win")):
        return "discussion"
    # Reddit often places image/video media links in the HTML body; if no media metadata is present,
    # keep the item as discussion/other rather than falsely claiming it is an image.
    return "discussion" if entry.get("comments") or "?" in title else "other"

def post_id(entry, url):
    raw = entry.get("id") or entry.get("guid") or url or entry.get("title", "")
    return hashlib.sha256(str(raw).encode()).hexdigest()

def keyword_match(text, include, exclude):
    low = text.lower()
    if include and not any(k.lower() in low for k in include):
        return False
    if any(k.lower() in low for k in exclude):
        return False
    return True

def webhook_url(env_name):
    if not env_name: return None
    return os.environ.get(env_name)

def send_webhook(url, franchise, category, entry, links):
    title = (entry.get("title") or "New Reddit post")[:240]
    post_url = entry.get("link", "")
    author = entry.get("author", "Reddit user")
    score = entry.get("score", "—")
    media_url = next((u for u in links if urlparse(u).netloc.lower().endswith(("i.redd.it", "preview.redd.it", "i.imgur.com"))), None)
    description = f"**r/{entry.get('_subreddit','')}** · u/{author} · ⬆ {score}\\n"
    if media_url: description += f"[Open media]({media_url})\\n"
    description += f"[View Reddit post]({post_url})"
    embed = {
        "title": title,
        "url": post_url,
        "description": description[:4000],
        "color": 5793266,
        "footer": {"text": f"{franchise} · {category} · Reddit"}
    }
    if category == "image" and media_url:
        embed["image"] = {"url": media_url}
    payload = {"embeds": [embed], "allowed_mentions": {"parse": []}}
    response = SESSION.post(url, json=payload, timeout=20)
    if response.status_code == 429:
        retry = float(response.headers.get("Retry-After", "2"))
        time.sleep(min(retry, 10))
        response = SESSION.post(url, json=payload, timeout=20)
    response.raise_for_status()

def main():
    sent = 0
    for key, franchise in CONFIG["franchises"].items():
        if not franchise.get("enabled", True): continue
        label = franchise.get("label", key)
        for source in franchise.get("subreddits", []):
            sub = source["name"].strip().replace("r/", "")
            sort = source.get("sort", "new")
            if sort not in ("new", "rising", "top", "controversial"): sort = "new"
            feed_url = f"https://www.reddit.com/r/{sub}/{sort}/.rss"
            try:
                parsed = feedparser.parse(feed_url, request_headers={"User-Agent": SESSION.headers["User-Agent"]})
                if getattr(parsed, "bozo", False) and not parsed.entries:
                    print(f"[WARN] RSS parse failed for r/{sub}: {parsed.bozo_exception}")
                    continue
                for entry in parsed.entries[:int(CONFIG["settings"].get("max_posts_per_feed_per_run", 20))]:
                    url = entry.get("link", "")
                    pid = post_id(entry, url)
                    if pid in SEEN: continue
                    title = entry.get("title", "")
                    summary = entry.get("summary", "")
                    links = links_from_entry(entry)
                    text = clean_html(title + " " + summary)
                    score = int(entry.get("score", 0) or 0)
                    minimum = int(franchise.get("minimum_score", CONFIG["settings"].get("minimum_score", 0)))
                    if score < minimum: continue
                    if not keyword_match(text, franchise.get("include_keywords", []), franchise.get("exclude_keywords", [])):
                        continue
                    category = classify(entry, links)
                    route_key = franchise.get("routes", {}).get(category) or franchise.get("routes", {}).get("other")
                    hook = webhook_url(route_key)
                    entry["_subreddit"] = sub
                    if hook and not CONFIG["settings"].get("dry_run", False):
                        send_webhook(hook, label, category, entry, links)
                        sent += 1
                        print(f"[SENT] {label} / {category}: {title[:100]}")
                    elif not hook:
                        print(f"[SKIP] No webhook configured for {label}/{category} ({route_key})")
                    SEEN.add(pid)
                    SEEN_ORDER.append(pid)
            except Exception as exc:
                print(f"[ERROR] {label} r/{sub}: {exc}")
    # Keep state bounded; newest IDs are appended as discovered.
    STATE["seen"] = SEEN_ORDER[-10000:]
    STATE_PATH.write_text(json.dumps(STATE, indent=2), encoding="utf-8")
    print(f"Completed. Messages sent: {sent}. Tracked IDs: {len(STATE['seen'])}")

if __name__ == "__main__":
    main()
