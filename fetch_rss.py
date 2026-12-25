import os
import json
import re
import feedparser
import urllib.request
from datetime import datetime, timezone
from supabase import create_client, Client

SUPABASE_URL = os.environ["SUPABASE_URL"]
SUPABASE_KEY = os.environ["SUPABASE_SERVICE_ROLE_KEY"]
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]

supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)

# 完全無料・ペイウォールなしの複数ソース（各分野3ソースずつ）
FEEDS = [
    # --- 地政学・国際情勢 ---
    {
        "source": "BBC World",
        "category": "geopolitics",
        "url": "https://feeds.bbci.co.uk/news/world/rss.xml",
    },
    {
        "source": "Al Jazeera",
        "category": "geopolitics",
        "url": "https://www.aljazeera.com/xml/rss/all.xml",
    },
    {
        "source": "The Diplomat",
        "category": "geopolitics",
        "url": "https://thediplomat.com/feed/",
    },
    # --- アメリカ市場・経済 ---
    {
        "source": "CNBC Business",
        "category": "us_market",
        "url": "https://www.cnbc.com/id/10001147/device/rss/rss.html",
    },
    {
        "source": "CNBC Economy",
        "category": "us_market",
        "url": "https://www.cnbc.com/id/20910258/device/rss/rss.html",
    },
    {
        "source": "Yahoo Finance",
        "category": "us_market",
        "url": "https://finance.yahoo.com/news/rssindex",
    },
    # --- 東南アジア・アジア市場 ---
    {
        "source": "CNA Asia",
        "category": "sea_market",
        "url": "https://www.channelnewsasia.com/api/v1/rss-outbound-feed?_format=xml&category=6511",
    },
    {
        "source": "CNA Business",
        "category": "sea_market",
        "url": "https://www.channelnewsasia.com/api/v1/rss-outbound-feed?_format=xml&category=6936",
    },
    {
        "source": "SEA Business Wire",
        "category": "sea_market",
        "url": "https://news.google.com/rss/search?q=Southeast+Asia+economy+OR+business+when:1d&hl=en-US&gl=US&ceid=US:en",
    },
]

# 有料ペイウォール系ドメインは除外
PAYWALL_DOMAINS = (
    "ft.com",
    "asia.nikkei.com",
    "nikkei.com",
    "wsj.com",
    "economist.com",
    "bloomberg.com",
    "nytimes.com",
)

def is_paywalled(url: str) -> bool:
    u = (url or "").lower()
    return any(d in u for d in PAYWALL_DOMAINS)

def call_gemini(prompt: str) -> str:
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
    with urllib.request.urlopen(req, timeout=45) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        return data["candidates"][0]["content"]["parts"][0]["text"]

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
        print(f"Could not infer user_id from existing cases: {e}")
    return None

def run():
    raw_items = []
    feed_rows = []
    now_iso = datetime.now(timezone.utc).isoformat()

    for feed in FEEDS:
        try:
            parsed = feedparser.parse(feed["url"])
            for entry in parsed.entries[:5]:
                link = entry.get("link", "")
                if not link or is_paywalled(link):
                    continue
                title = entry.get("title", "").strip()
                summary = clean_html(entry.get("summary", ""))[:350]
                item = {
                    "source": feed["source"],
                    "category": feed["category"],
                    "title": title,
                    "url": link,
                    "summary": summary,
                }
                raw_items.append(item)
                feed_rows.append({
                    **item,
                    "published_at": now_iso,
                })
        except Exception as e:
            print(f"Error fetching {feed['source']}: {e}")

    if not raw_items:
        print("No RSS items fetched.")
        return

    # 1. Live Wire（kio_news_feedテーブル）に保存
    try:
        supabase.table("kio_news_feed").upsert(
            feed_rows, on_conflict="url", ignore_duplicates=True
        ).execute()
        print(f"Synced {len(feed_rows)} items to kio_news_feed.")
    except Exception as e:
        print(f"Error syncing to kio_news_feed: {e}")

    # 2. 既存のcasesのURLと重複するものは除外
    existing_res = supabase.table("cases").select("evidence_urls").limit(200).execute()
    existing_urls = set()
    for row in (existing_res.data or []):
        for u in (row.get("evidence_urls") or []):
            existing_urls.add(u)

    candidates = [x for x in raw_items if x["url"] not in existing_urls][:24]
    if not candidates:
        print("No new candidate articles for auto-case.")
        return

    prompt = f"""
あなたはビジネス・地政学リサーチのアナリストです。
以下の複数ソースのニュース一覧から「世界的な地政学的リスク」および「東南アジア・アメリカ市場でのビジネス意思決定」に本当に重要なものだけを最大4件まで厳選してください。

出力は以下のJSON配列形式のみとしてください。大げさな表現やAIっぽい前置きは使わず、実務的なトーンで書いてください。
題名(title)は必ず「英語の簡潔なヘッドライン / 日本語の短い要点」のように英語と日本語を混ぜてください。

[
  {{
    "title": "US Tariff Move / 米国関税措置の東南アジア製造業への波及",
    "summary": "1〜2文で端的に要点を記載",
    "location": "Singapore / USA / Global などの地域名",
    "tags": ["US-MKT", "SEA", "GEO"],
    "source_url": "元の記事URL",
    "source_name": "元のメディア名",
    "body": "# [title]\\n\\n- **Source:** [source_name] ([source_url])\\n\\n## Key Points\\n- (英語で要点1)\\n- (日本語で要点2)\\n\\n## Business Implication\\n(実務・市場への影響を2文程度で簡潔に)"
  }}
]

候補ニュース一覧:
{json.dumps(candidates, ensure_ascii=False)}
"""
    raw_json = call_gemini(prompt)
    cleaned_json = raw_json.replace("```json", "").replace("```", "").strip()
    selected = json.loads(cleaned_json)
    if not isinstance(selected, list) or not selected:
        print("No important articles selected.")
        return

    default_user_id = resolve_user_id()
    if not default_user_id:
        raise RuntimeError("Missing user_id: set KIO_USER_ID secret or ensure at least one row in cases has user_id.")

    today_str = datetime.now(timezone.utc).strftime("%m%d")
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

if __name__ == "__main__":
    run()
