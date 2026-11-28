"""Temporary: a sample of Connecticut's upcoming calendar events (run on GitHub's servers)."""
import collections, json, sys
sys.path.insert(0, "scraper")
import main as M   # the scraper's fetcher fills in Connecticut's missing intermediate certificate
ev = json.loads(M.fetch_text("https://www.cga.ct.gov/basin/api/v1/calendar-events/", timeout=60) or "[]")
print("events", len(ev))
print("mtg_for", collections.Counter(e.get("mtg_for") for e in ev))
print("mtg_type", collections.Counter(e.get("mtg_type") for e in ev))
up = sorted([e for e in ev if (e.get("str_date") or "") >= "2026-11-28"], key=lambda e: e["str_date"])
print("upcoming", len(up), collections.Counter(e.get("mtg_for") for e in up), collections.Counter(e.get("mtg_type") for e in up))
print("with agenda url", sum(1 for e in up if e.get("url")))
print("FIXTURE_START")
print(json.dumps(up[:60], separators=(",", ":")))
print("FIXTURE_END")
print("titles:", sorted({e["title"] for e in up})[:80])
