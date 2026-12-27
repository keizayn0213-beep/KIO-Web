"""KIO Weekly Digest.

Reads the last 7 days of cases from Supabase, asks Gemini for a weekly
briefing, and files it back into `cases` as a WEEKLY/DIGEST case.

Replaces the previous inline `python -c "..."` one-liner in
.github/workflows/weekly_digest.yml, which failed on 2026-12-27 with no
readable log. This version mirrors fetch_rss.py's patterns: retries on
transient Gemini errors, code-fence stripping, tolerant JSON parsing,
an idempotency check on the WK-YYYYMMDD case code, and a printed line
at each stage so a failure log says where it stopped.
"""

import json
import os
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

from supabase import create_client

SUPABASE_URL = os.environ["SUPABASE_URL"]
SUPABASE_KEY = os.environ["SUPABASE_SERVICE_ROLE_KEY"]
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]

supabase = create_client(SUPABASE_URL, SUPABASE_KEY)


def call_gemini(prompt: str, retries: int = 3) -> str:
    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"gemini-3.5-flash-lite:generateContent?key={GEMINI_API_KEY}"
    )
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
            candidates = data.get("candidates") or []
            if not candidates:
                raise RuntimeError(f"Gemini returned no candidates: {json.dumps(data)[:500]}")
            parts = candidates[0].get("content", {}).get("parts") or []
            text = "".join(p.get("text", "") for p in parts).strip()
            if not text:
                raise RuntimeError(f"Gemini returned empty text: {json.dumps(data)[:500]}")
            return text
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:500]
            if e.code in (429, 500, 503) and attempt < retries - 1:
                wait = 5 * (attempt + 1)
                print(f"Gemini API HTTP {e.code}, retrying in {wait}s... {body}")
                time.sleep(wait)
                continue
            raise RuntimeError(f"Gemini API HTTP {e.code}: {body}") from e


def parse_digest(raw: str) -> dict:
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip())
    parsed = json.loads(cleaned)
    if isinstance(parsed, list):  # model sometimes wraps the object in a list
        parsed = parsed[0] if parsed else {}
    if not isinstance(parsed, dict):
        raise RuntimeError(f"Unexpected digest JSON shape: {cleaned[:500]}")
    return {
        "title": parsed.get("title") or "KIO Weekly Digest / 週次ブリーフィング",
        "summary": parsed.get("summary") or "",
        "body": parsed.get("body") or "",
    }


def resolve_user_id() -> str | None:
    env_uid = (os.environ.get("KIO_USER_ID") or "").strip()
    if env_uid:
        return env_uid
    res = supabase.table("cases").select("user_id").not_.is_("user_id", "null").limit(1).execute()
    if res.data and res.data[0].get("user_id"):
        return res.data[0]["user_id"]
    return None


def run() -> None:
    now = datetime.now(timezone.utc)
    case_code = "WK-" + now.strftime("%Y%m%d")

    existing = supabase.table("cases").select("case_code").eq("case_code", case_code).limit(1).execute()
    if existing.data:
        print(f"{case_code} already exists; nothing to do.")
        return

    since = (now - timedelta(days=7)).isoformat()
    rows = (
        supabase.table("cases")
        .select("case_code,title,summary,location,tags")
        .gte("created_at", since)
        .limit(40)
        .execute()
        .data
        or []
    )
    print(f"Fetched {len(rows)} cases from the last 7 days.")
    if not rows:
        print("No cases this week; skipping digest.")
        return
    for row in rows:  # keep the prompt bounded
        row["summary"] = (row.get("summary") or "")[:300]

    uid = resolve_user_id()
    if not uid:
        raise RuntimeError("Could not resolve user_id (KIO_USER_ID secret empty and no cases carry one).")

    prompt = (
        "直近1週間のケースから週次ブリーフィングをJSON "
        '{"title":"...","summary":"...","body":"..."} で作成。'
        "titleは日英ミックス。実務トーン。"
        + json.dumps(rows, ensure_ascii=False)
    )
    digest = parse_digest(call_gemini(prompt))
    print(f"Digest drafted: {digest['title']}")

    supabase.table("cases").insert(
        {
            "user_id": uid,
            "case_code": case_code,
            "status": "ACTIVE",
            "reliability": "B",
            "source_type": "OSINT",
            "location": "Global",
            "title": digest["title"],
            "tags": ["WEEKLY", "DIGEST"],
            "summary": digest["summary"],
            "body": digest["body"],
            "updated_at": now.isoformat(),
        }
    ).execute()
    print(f"Filed {case_code}.")


if __name__ == "__main__":
    run()
