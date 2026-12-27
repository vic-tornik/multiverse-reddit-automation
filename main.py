import os
import json
import re
import time
import hashlib
import html
from pathlib import Path
from urllib.parse import urlparse

import requests
import feedparser

ROOT = Path(__file__).resolve().parent
CONFIG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
SETTINGS = CONFIG.get("settings", {})
STATE_PATH = ROOT / SETTINGS.get("state_file", "data/seen.json")
STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
try:
    STATE = json.loads(STATE_PATH.read_text(encoding="utf-8"))
except (OSError, json.JSONDecodeError):
    STATE = {"seen": []}

SEEN_ORDER = list(dict.fromkeys(STATE.get("seen", [])))
SEEN = set(SEEN_ORDER)
SESSION = requests.Session()
SESSION.headers.update({
    "User-Agent": SETTINGS.get("user_agent", "Mozilla/5.0 (compatible; MultiverseRedditRelay/1.1)"),
    "Accept": "application/atom+xml, application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
})

IMAGE_EXT = (".jpg", ".jpeg", ".png", ".gif", ".webp")
VIDEO_EXT = (".mp4", ".webm", ".mov", ".gifv")
IMAGE_HOSTS = ("i.redd.it", "i.imgur.com", "preview.redd.it")
VIDEO_HOSTS = ("v.redd.it", "redgifs.com", "gfycat.com", "youtube.com", "youtu.be")


def log(message):
    print(message, flush=True)


def clean_html(value):
    value = re.sub(r"<(script|style).*?>.*?</\\1>", " ", value or "", flags=re.I | re.S)
    value = re.sub(r"<[^>]+>", " ", value)
    return re.sub(r"\\s+", " ", html.unescape(value)).strip()


def links_from_entry(entry):
    found = []
    for link in entry.get("links", []):
        if link.get("href"):
            found.append(link["href"])
    for key in ("link", "summary", "description", "content"):
        value = entry.get(key, "")
        if isinstance(value, list):
            value = " ".join(str(x.get("value", "")) for x in value if isinstance(x, dict))
        found.extend(re.findall(r"""https?://[^\\s"'<>]+""", str(value)))
    return list(dict.fromkeys(url.rstrip(").,]") for url in found))


def classify(entry, links):
    title = (entry.get("title", "") or "").lower()
    body = clean_html(entry.get("summary", "") or "")
    text = title + " " + body
    hosts = [urlparse(url).netloc.lower() for url in links]
    paths = [urlparse(url).path.lower() for url in links]
    if any(path.endswith(IMAGE_EXT) for path in paths) or any(h.endswith(IMAGE_HOSTS) for h in hosts):
        return "image"
    if any(path.endswith(VIDEO_EXT) for path in paths) or any(any(x in h for x in VIDEO_HOSTS) for h in hosts):
        return "video"
    if any(x in text for x in ("official announcement", "release date", "trailer", "new episode", "chapter", "update", "news")):
        return "news"
    if any(x in text for x in ("discussion", "what do you think", "theory", "question", "who would win")):
        return "discussion"
    return "discussion" if entry.get("comments") or "?" in title else "other"


def post_id(entry, url):
    raw = entry.get("id") or entry.get("guid") or url or entry.get("title", "")
    return hashlib.sha256(str(raw).encode("utf-8")).hexdigest()


def keyword_match(text, include, exclude):
    text = text.lower()
    return (not include or any(x.lower() in text for x in include)) and not any(x.lower() in text for x in exclude)


def fetch_feed(feed_url, subreddit):
    last_error = None
    for attempt in range(1, 4):
        try:
            response = SESSION.get(feed_url, timeout=25)
            log(f"[FEED] r/{subreddit}: HTTP {response.status_code} (attempt {attempt}/3)")
            if response.status_code == 429 or response.status_code >= 500:
                if attempt < 3:
                    try:
                        delay = min(float(response.headers.get("Retry-After", attempt * 3)), 15)
                    except ValueError:
                        delay = attempt * 3
                    time.sleep(delay)
                    continue
            response.raise_for_status()
            parsed = feedparser.parse(response.content)
            if parsed.bozo and not parsed.entries:
                raise RuntimeError(f"RSS parse error: {parsed.bozo_exception}")
            log(f"[FEED] r/{subreddit}: parsed {len(parsed.entries)} entries")
            if parsed.bozo:
                log(f"[WARN] r/{subreddit}: partial RSS parse warning: {parsed.bozo_exception}")
            return parsed.entries
        except (requests.RequestException, RuntimeError, ValueError) as exc:
            last_error = exc
            if attempt < 3:
                time.sleep(attempt * 2)
    raise RuntimeError(f"Failed after 3 attempts: {last_error}")


def send_webhook(url, franchise, category, entry, links):
    post_url = entry.get("link", "")
    media_url = next((x for x in links if urlparse(x).netloc.lower().endswith(IMAGE_HOSTS)), None)
    lines = [f"**r/{entry.get('_subreddit', '')}** · u/{entry.get('author', 'Reddit user')} · ⬆ {entry.get('score', '—')}"]
    if media_url:
        lines.append(f"[Open media]({media_url})")
    lines.append(f"[View Reddit post]({post_url})")
    embed = {
        "title": (entry.get("title") or "New Reddit post")[:240],
        "url": post_url,
        "description": "\\n".join(lines)[:4000],
        "color": 5793266,
        "footer": {"text": f"{franchise} · {category} · Reddit"},
    }
    if category == "image" and media_url:
        embed["image"] = {"url": media_url}
    payload = {"embeds": [embed], "allowed_mentions": {"parse": []}}
    response = SESSION.post(url, json=payload, timeout=20)
    if response.status_code == 429:
        try:
            delay = min(float(response.headers.get("Retry-After", "2")), 10)
        except ValueError:
            delay = 2
        time.sleep(delay)
        response = SESSION.post(url, json=payload, timeout=20)
    if response.status_code not in (200, 204):
        raise RuntimeError(f"Discord HTTP {response.status_code}: {(response.text or '')[:300]}")
    log(f"[DISCORD] Webhook accepted message (HTTP {response.status_code})")


def main():
    sent = feed_errors = delivery_errors = candidates = missing_hooks = filtered = feeds = 0
    log("=== Multiverse Reddit Relay ===")
    log(f"[CONFIG] franchises={len(CONFIG.get('franchises', {}))}; dry_run={SETTINGS.get('dry_run', False)}")
    log(f"[STATE] already tracked IDs={len(SEEN)}")

    for key, franchise in CONFIG.get("franchises", {}).items():
        if not franchise.get("enabled", True):
            log(f"[DISABLED] {franchise.get('label', key)}")
            continue
        label = franchise.get("label", key)
        for source in franchise.get("subreddits", []):
            feeds += 1
            sub = source["name"].strip().removeprefix("r/")
            sort = source.get("sort", "new")
            if sort not in ("new", "rising", "top", "controversial"):
                log(f"[WARN] Invalid sort '{sort}' for r/{sub}; using new")
                sort = "new"
            feed_url = f"https://www.reddit.com/r/{sub}/{sort}/.rss"
            log(f"[CHECK] {label}: {feed_url}")
            try:
                entries = fetch_feed(feed_url, sub)
            except Exception as exc:
                feed_errors += 1
                log(f"[FEED ERROR] {label}/r/{sub}: {exc}")
                continue

            for entry in entries[:int(SETTINGS.get("max_posts_per_feed_per_run", 20))]:
                url = entry.get("link", "")
                pid = post_id(entry, url)
                if pid in SEEN:
                    continue
                title = entry.get("title", "")
                links = links_from_entry(entry)
                searchable = clean_html(title + " " + entry.get("summary", ""))
                try:
                    score = int(entry.get("score", 0) or 0)
                except (TypeError, ValueError):
                    score = 0
                minimum = int(franchise.get("minimum_score", SETTINGS.get("minimum_score", 0)))
                if score < minimum or not keyword_match(searchable, franchise.get("include_keywords", []), franchise.get("exclude_keywords", [])):
                    filtered += 1
                    continue

                category = classify(entry, links)
                routes = franchise.get("routes", {})
                route_name = routes.get(category) or routes.get("other")
                webhook = os.environ.get(route_name, "").strip() if route_name else ""
                entry["_subreddit"] = sub
                candidates += 1

                if SETTINGS.get("dry_run", False):
                    log(f"[DRY RUN] Would send {label}/{category}: {title[:100]}")
                    continue
                if not webhook:
                    missing_hooks += 1
                    log(f"[MISSING WEBHOOK] {label}/{category}: secret '{route_name or 'not configured'}' is empty; post not marked seen.")
                    continue
                try:
                    send_webhook(webhook, label, category, entry, links)
                    sent += 1
                    SEEN.add(pid)
                    SEEN_ORDER.append(pid)
                    log(f"[SENT] {label}/{category}: {title[:100]}")
                except Exception as exc:
                    delivery_errors += 1
                    log(f"[DELIVERY ERROR] {label}/{category}: {exc}; post not marked seen.")

    STATE["seen"] = SEEN_ORDER[-10000:]
    STATE_PATH.write_text(json.dumps(STATE, indent=2), encoding="utf-8")
    log("=== Run summary ===")
    log(f"Feeds checked: {feeds}")
    log(f"Matching candidates: {candidates}")
    log(f"Filtered out: {filtered}")
    log(f"Missing webhook routes: {missing_hooks}")
    log(f"Feed errors: {feed_errors}")
    log(f"Delivery errors: {delivery_errors}")
    log(f"Messages sent: {sent}")
    log(f"Tracked IDs: {len(STATE['seen'])}")
    if feed_errors or delivery_errors:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
