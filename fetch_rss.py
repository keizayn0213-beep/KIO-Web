import os
import feedparser
from datetime import datetime
from supabase import create_client, Client

SUPABASE_URL = os.environ["SUPABASE_URL"]
SUPABASE_KEY = os.environ["SUPABASE_SERVICE_ROLE_KEY"]
supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)

FEEDS = [
    {
        "source": "FT Geopolitics",
        "category": "geopolitics",
        "url": "https://www.ft.com/geopolitics?format=rss",
    },
    {
        "source": "CNBC Business",
        "category": "us_market",
        "url": "https://www.cnbc.com/id/10001147/device/rss/rss.html",
    },
    {
        "source": "Southeast Asia Market",
        "category": "sea_market",
        # Google News RSS経由で過去24時間の東南アジア×ビジネスを安定取得
        "url": "https://news.google.com/rss/search?q=Southeast+Asia+business+when:1d&hl=en-US&gl=US&ceid=US:en",
    },
]

def run():
    rows = []
    for feed in FEEDS:
        parsed = feedparser.parse(feed["url"])
        for entry in parsed.entries[:10]:  # 各ソース最新10件だけ取得
            rows.append({
                "source": feed["source"],
                "category": feed["category"],
                "title": entry.get("title", ""),
                "url": entry.get("link", ""),
                "summary": entry.get("summary", "")[:500],
                "published_at": datetime.utcnow().isoformat(),
            })

    if rows:
        # urlが重複していたら無視して新規だけ入れる
        supabase.table("kio_news_feed").upsert(rows, on_conflict="url", ignore_duplicates=True).execute()
        print(f"Processed {len(rows)} articles.")

if __name__ == "__main__":
    run()
