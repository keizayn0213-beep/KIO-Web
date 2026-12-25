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

# 完全無料・ペイウォールなしの3ソースのみ
FEEDS = [
    {
        "source": "BBC World",
        "category": "geopolitics",
        "url": "https://feeds.bbci.co.uk/news/world/rss.xml",
    },
    {
        "source": "CNBC Business",
        "category": "us_market",
        "url": "https://www.cnbc.com/id/10001147/device/rss/rss.html",
    },
    {
        "source": "CNA Asia",
        "category": "sea_market",
        "url": "https://www.channelnewsasia.com/api/v1/rss-outbound-feed?_format=xml&category=6511",
    },
]

# 有料ペイウォール系ドメインは念のため除外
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

def run():
    raw_items = []
    for feed in FEEDS:
        parsed = feedparser.parse(feed["url"])
        for entry in parsed.entries[:8]:
            link = entry.get("link", "")
            if not link or is_paywalled(link):
                continue
            raw_items.append({
                "source": feed["source"],
                "category": feed["category"],
                "title": entry.get("title", "").strip(),
                "url": link,
                "summary": clean_html(entry.get("summary", ""))[:300],
            })

    if not raw_items:
        print("No RSS items fetched.")
        return

    # 既存のURLと重複するものは除外
    existing_res = supabase.table("cases").select("evidence_urls").limit(200).execute()
    existing_urls = set()
    for row in (existing_res.data or []):
        for u in (row.get("evidence_urls") or []):
            existing_urls.add(u)

    candidates = [x for x in raw_items if x["url"] not in existing_urls][:20]
    if not candidates:
        print("No new candidate articles.")
        return

    prompt = f"""
あなたはビジネス・地政学リサーチのアナリストです。
以下のニュース一覧から「世界的な地政学的リスク」および「東南アジア・アメリカ市場でのビジネス意思決定」に本当に重要なものだけを最大4件まで厳選してください。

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
    selected = json.loads(raw_json)
    if not isinstance(selected, list) or not selected:
        print("No important articles selected.")
        return

    today_str = datetime.now(timezone.utc).strftime("%m%d")
    inserted = 0
    for idx, item in enumerate(selected, start=1):
        src_url = item.get("source_url", "")
        if is_paywalled(src_url):
            continue
        case_row = {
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
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        supabase.table("cases").insert(case_row).execute()
        inserted += 1

    print(f"Auto-created {inserted} high-priority cases.")

if __name__ == "__main__":
    run()
