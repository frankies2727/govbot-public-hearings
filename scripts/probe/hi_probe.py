"""Temporary: a real Hawaii hearing notice (run on GitHub's servers)."""
import sys
sys.path.insert(0, "scraper")
import main as M
for u in ["https://www.capitol.hawaii.gov/sessions/session2026/hearingnotices/HEARING_CPC-JUD-TRN_12-02-26_INFO_.HTM",
          "https://www.capitol.hawaii.gov/session/upcominghearingsfiltered.aspx"]:
    t = M.fetch_text(u, timeout=40)
    print("=====", u, None if t is None else len(t))
    if t:
        print("BODY_START"); print(t[:12000]); print("BODY_END")
