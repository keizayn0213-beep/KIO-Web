import os
import json
import re
import time
import feedparser
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from supabase import create_client, Client

SUPABASE_URL = os.environ["SUPABASE_URL"]
SUPABASE_KEY = os.environ["SUPABASE_SERVICE_ROLE_KEY"]
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]

supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)

FEEDS = [
    {"source": "BBC World", "category": "geopolitics", "url": "https://feeds.bbci.co.uk/news/world/rss.xml"},
    {"source": "Al Jazeera", "category": "geopolitics", "url": "https://www.aljazeera.com/xml/rss/all.xml"},
    {"source": "The Diplomat", "category": "geopolitics", "url": "https://thediplomat.com/feed/"},
    {"source": "CNBC Business", "category": "us_market", "url": "https://www.cnbc.com/id/10001147/device/rss/rss.html"},
    {"source": "CNBC Economy", "category": "us_market", "url": "https://www.cnbc.com/id/20910258/device/rss/rss.html"},
    {"source": "Yahoo Finance", "category": "us_market", "url": "https://finance.yahoo.com/news/rssindex"},
    {"source": "CNA Asia", "category": "sea_market", "url": "https://www.channelnewsasia.com/api/v1/rss-outbound-feed?_format=xml&category=6511"},
    {"source": "CNA Business", "category": "sea_market", "url": "https://www.channelnewsasia.com/api/v1/rss-outbound-feed?_format=xml&category=6936"},
    {"source": "SEA Business Wire", "category": "sea_market", "url": "https://news.google.com/rss/search?q=Southeast+Asia+economy+OR+business+when:1d&hl=en-US&gl=US&ceid=US:en"},
]

PAYWALL_DOMAINS = (
    "ft.com", "asia.nikkei.com", "nikkei.com", "wsj.com",
    "economist.com", "bloomberg.com", "nytimes.com",
)

def is_paywalled(url: str) -> bool:
    u = (url or "").lower()
    return any(d in u for d in PAYWALL_DOMAINS)

def call_gemini(prompt: str, retries: int = 3) -> str:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent?key={GEMINI_API_KEY}"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json"},
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=45) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return data["candidates"][0]["content"]["parts"][0]["text"]
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 503) and attempt < retries - 1:
                wait = 5 * (attempt + 1)
                print(f"Gemini API HTTP {e.code}, retrying in {wait}s...")
                time.sleep(wait)
                continue
            raise

def clean_html(text: str) -> str:
    return re.sub(r"<[^>]+>", "", text or "").strip()

def resolve_user_id() -> str | None:
    env_uid = (os.environ.get("KIO_USER_ID") or "").strip()
    if env_uid:
        return env_uid
    try:
        res = supabase.table("cases").select("user_id").not_.is_("user_id", "null").limit(1).execute()
        if res.data and res.data[0].get("user_id"):
            return res.data[0]["user_id"]
    except Exception as e:
        print(f"Could not infer user_id: {e}")
    return None

def cleanup_old_feed(days: int = 30) -> None:
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    try:
        supabase.table("kio_news_feed").delete().lt("created_at", cutoff).execute()
        print(f"Cleaned kio_news_feed older than {days} days.")
    except Exception as e:
        print(f"Feed cleanup skipped: {e}")

def run():
    raw_items, feed_rows = [], []
    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.isoformat()

    for feed in FEEDS:
        try:
            parsed = feedparser.parse(feed["url"])
            for entry in parsed.entries[:5]:
                link = entry.get("link", "")
                if not link or is_paywalled(link):
                    continue
                item = {
                    "source": feed["source"],
                    "category": feed["category"],
                    "title": entry.get("title", "").strip(),
                    "url": link,
                    "summary": clean_html(entry.get("summary", ""))[:350],
                }
                raw_items.append(item)
                feed_rows.append({**item, "published_at": now_iso})
        except Exception as e:
            print(f"Error fetching {feed['source']}: {e}")

    if not raw_items:
        print("No RSS items fetched.")
        return

    try:
        supabase.table("kio_news_feed").upsert(feed_rows, on_conflict="url", ignore_duplicates=True).execute()
        print(f"Synced {len(feed_rows)} items to kio_news_feed.")
    except Exception as e:
        print(f"Error syncing to kio_news_feed: {e}")

    existing_res = supabase.table("cases").select("evidence_urls").limit(200).execute()
    existing_urls = {u for row in (existing_res.data or []) for u in (row.get("evidence_urls") or [])}
    candidates = [x for x in raw_items if x["url"] not in existing_urls][:24]

    if candidates:
        prompt = f"""
あなたはビジネス・地政学リサーチのアナリストです。
以下の複数ソースから「世界的な地政学的リスク」および「東南アジア・アメリカ市場でのビジネス意思決定」に本当に重要なものだけを最大4件厳選してください。
AIっぽい前置きは禁止。題名(title)は「英語の簡潔なヘッドライン / 日本語の短い要点」で日英ミックスにしてください。
代表的な都市・国の緯度経度（lat, lng、不明ならnull）も付けてください。

[
  {{
    "title": "US Tariff Move / 米国関税措置の東南アジア製造業への波及",
    "summary": "1〜2文で端的に要点",
    "location": "Singapore",
    "lat": 1.3521,
    "lng": 103.8198,
    "tags": ["US-MKT", "SEA", "GEO"],
    "source_url": "元の記事URL",
    "source_name": "元のメディア名",
    "body": "# [title]\\n\\n- **Source:** [source_name] ([source_url])\\n\\n## Key Points\\n- (英語要点)\\n- (日本語要点)\\n\\n## Business Implication\\n(実務・市場への影響を2文程度で簡潔に)"
  }}
]

候補ニュース一覧:
{json.dumps(candidates, ensure_ascii=False)}
"""
        raw_json = call_gemini(prompt)
        cleaned_json = re.sub(r"^```json\s*|\s*```$", "", raw_json.strip())
        selected = json.loads(cleaned_json)

        default_user_id = resolve_user_id()
        if isinstance(selected, list) and selected and default_user_id:
            today_str = now_dt.strftime("%m%d")
            inserted = 0
            for idx, item in enumerate(selected, start=1):
                src_url = item.get("source_url", "")
                if is_paywalled(src_url):
                    continue
                case_row = {
                    "user_id": default_user_id,
                    "case_code": f"BRF-{today_str}-{idx:02d}",
                    "status": "ACTIVE",
                    "reliability": "B",
                    "source_type": "OSINT",
                    "location": item.get("location", "Global"),
                    "lat": item.get("lat"),
                    "lng": item.get("lng"),
                    "title": item.get("title", "Untitled"),
                    "tags": item.get("tags", ["WIRE"]),
                    "summary": item.get("summary", ""),
                    "body": item.get("body", ""),
                    "evidence_urls": [src_url] if src_url else [],
                    "updated_at": now_iso,
                }
                supabase.table("cases").insert(case_row).execute()
                inserted += 1
            print(f"Auto-created {inserted} high-priority cases.")

    cleanup_old_feed(30)

if __name__ == "__main__":
    run()
