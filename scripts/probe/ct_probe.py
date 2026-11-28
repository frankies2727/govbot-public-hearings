"""Temporary: look at what Connecticut's legislature site serves (run on GitHub's servers)."""
import re, ssl, urllib.request
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"}
ctx = ssl.create_default_context()
import sys
sys.path.insert(0, "scraper")
import main as M   # the scraper's own fetcher: fills in a missing intermediate certificate like a browser does
def get(u):
    body = M.fetch_text(u, timeout=30)
    return ("OK" if body is not None else "ERR"), "", body or ""
for u in ["https://www.cga.ct.gov/basin/api/v1/calendar-events/",
          "https://www.cga.ct.gov/basin/api/v1/calendar-events/?comm_code=HSG",
          "https://www.cga.ct.gov/basin/fullcalendar/commevents.php?comm_code=PH",
          "https://www.cga.ct.gov/basin/fullcalendar/commevents.php",
          "https://www.cga.ct.gov/calendarofevents.asp",
          "https://www.cga.ct.gov/asp/menu/cgacommittees.asp",
          "https://www.cga.ct.gov/asp/content/committees.asp",
          "https://www.cga.ct.gov/pub/data/committee.csv",
          "https://www.cga.ct.gov/2025/RRdata/ca/pdf/2025ca-00128-R001100RR-ca.pdf"]:
    st, ct, body = get(u)
    print("=====", u, st, ct, len(body))
    print(body[:700].replace("\n", " "))
    codes = sorted(set(re.findall(r"comm_code=([A-Z0-9]+)", body)))
    if codes: print("comm_codes:", len(codes), " ".join(codes))
    urls = sorted(set(re.findall(r"(?:basin|fullcalendar|calendar)[^\"' )]*", body)))[:20]
    if urls: print("data urls:", urls)
