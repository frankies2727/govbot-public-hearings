#!/usr/bin/env python3
"""Scrape upcoming committee hearings (and best-effort witness-slip counts) for
the jurisdictions the Govbot Public Hearings site shows.

Unlike the bill dataset (OpenStates -> git-repos-as-datasets), committee hearings
are *live* artifacts published by each statehouse on its own machine-readable
endpoint. govbot does not get them from OpenStates, so this action taps the
sources directly:

* Illinois     -> ilga.gov Hearings JSON API (per chamber, date range)
* Washington   -> leg.wa.gov CommitteeMeetingService SOAP/XML
* Massachusetts -> malegislature.gov Hearings JSON API (list + per-hearing detail)
* Alaska        -> akleg.gov BASIS meetings JSON API (one document per legislature)
* USA (Federal) -> federalregister.gov API: rules whose public comment period is open
* Chicago       -> the City Clerk's eLMS API (council + committee meetings)
* Every other state -> its legislature's own website, read by Open States' open-source
                   meeting scrapers that the refresh workflow runs (--os-events)

Every meeting is also kept in data/ (--data-dir: one JSON file each, history included) and
published as CSV + iCalendar downloads (--downloads-dir site/downloads).

The output is one document matching schemas/govbot.hearings.schema.json, written to
site/hearings.json. The refresh workflow runs this every 12 hours, so the site shows
near-future committee activity that Govbot's daily bill snapshot cannot.

Design rules (see CLAUDE.md):
* Only the Python standard library — no scraper deps, runs in a bare CI step.
* Fail loudly, recover gracefully: any source that errors degrades to zero
  hearings for that jurisdiction, never a crash. A caller that gets an empty
  document keeps the committed sample instead (see .github/workflows/refresh.yml).
* Pure parsers (parse_*) take raw text and are exercised offline by snapshot
  fixtures under __snapshots__/; only the fetch_* helpers touch the network.
* Witness-slip COUNTS are best-effort. Many capitols only expose counts while a
  slip window is open (a canceled hearing's slip page returns an error page), so
  slips are optional per the schema and their absence is normal. The reliable,
  always-useful signal is the hearing itself plus a deep link to file.

Usage:
    # Live (what the refresh workflow runs):
    python3 scraper/main.py --jurisdictions il,wa,ma,ak,us \
        --output site/hearings.json

    # Offline, deterministic — rebuild the snapshot from fixtures:
    python3 scraper/main.py --from-fixtures scraper/__snapshots__/raw \
        --now 2026-08-28T00:00:00Z --output -
"""

import argparse
import base64
import collections
import html
import http.client
import json
import re
import shutil
import ssl
import subprocess
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from xml.etree import ElementTree as ET

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36")
FETCH_TIMEOUT = 15
# Illinois General Assembly id for the current (104th) GA and its session id,
# as used by ilga.gov's own Hearings API and witness-slip URLs.
IL_GA_ID = 18
IL_SESSION_ID = 114
# Rolling window: from today through ~6 weeks out. Only upcoming hearings are
# shown (past ones are filtered in assemble), and committee calendars rarely
# post further than this.
WINDOW_BACK_DAYS = 0
WINDOW_FWD_DAYS = 45

# Jurisdiction participation portals (where a resident actually files/​signs in).
# The two federal places, told apart wherever they're listed (the page's "How to take part" list, the panel).
PLACE_HINTS = {"us": "Public comment on proposed rules, e.g. EPA, FAA",
               "usa": "Committee hearings, e.g. House Judiciary"}

JURISDICTIONS = {
    "il": {
        "code": "il", "name": "Illinois", "participation": "witness_slip",
        "portal_url": "https://my.ilga.gov/",
    },
    "wa": {
        "code": "wa", "name": "Washington", "participation": "committee_sign_in",
        "portal_url": "https://app.leg.wa.gov/csi/",
    },
    "ma": {
        "code": "ma", "name": "Massachusetts", "participation": "written_testimony",
        "portal_url": "https://malegislature.gov/",
    },
    "ak": {
        "code": "ak", "name": "Alaska", "participation": "public_comment",
        "portal_url": "https://www.akleg.gov/poms/",
    },
    "us": {
        "code": "us", "name": "Federal agencies", "participation": "public_comment",
        "portal_url": "https://www.regulations.gov/",
    },
    # Congress's committee hearings. "usa" is Govbot's code for federal bills, so the bills on
    # each agenda pick up Govbot's titles; "us" stays the Federal Register's comment periods.
    "usa": {
        "code": "usa", "name": "Congress", "participation": "contact_only",
        "portal_url": "https://www.congress.gov/members/find-your-member",
        # "See all" goes to the Library of Congress's schedule of every committee meeting.
        "full_list_url": "https://www.congress.gov/committee-schedule",
        "how_to": ("Congressional hearings hear from invited witnesses. You weigh in by contacting "
                   "your representative and senators, who sit on the committees; some committees "
                   "also accept written statements from the public for the hearing record (each "
                   "committee's site says how)."),
    },
    # The first city. A 3-letter code so it can never clash with a state's.
    "chi": {
        "code": "chi", "name": "Chicago City Council", "participation": "public_comment",
        "portal_url": ("https://www.chicityclerk.com/about-city-government-chicago-city-council"
                       "#ChicagoCityCouncilPublicCommentProcess"),
        # "See all" goes to the Clerk's own meeting list, not the comment rules.
        "full_list_url": "https://chicityclerkelms.chicago.gov/Meetings/",
    },
    # Local governments read from Legistar (LEGISTAR below). how_to is from each one's own rules page.
    "cook": {
        "code": "cook", "name": "Cook County Board", "participation": "public_comment",
        "portal_url": "https://cook-county.legistar.com/Calendar.aspx",
        "how_to": ("To speak at a Cook County Board or committee meeting, register with the Board Secretary at least "
                   "24 hours before it (each meeting's notice links its sign-up form), then speak for up to three "
                   "minutes in person or remotely on an item on that meeting's agenda. You can instead email written "
                   "comments to cookcounty.board@cookcountyil.gov; those sent at least 24 hours ahead go to every "
                   "commissioner and are posted with the meeting. Or file a Record of Committee Witness form to say you "
                   "support or oppose an item without speaking."),
        "full_list_url": "https://cook-county.legistar.com/Calendar.aspx",
    },
    "cle": {
        "code": "cle", "name": "Cleveland City Council", "participation": "public_comment",
        "portal_url": "https://www.clevelandcitycouncil.gov/public-comment",
        "participate_url": "https://www.clevelandcitycouncil.gov/public-comment",
        "participate_label": "Register to speak",
        "how_to": ("To speak at a regular Monday evening Cleveland City Council meeting, register between noon the "
                   "Wednesday before and 2 p.m. that Monday: online, in person at City Hall Room 220, or by emailing "
                   "the form to publiccomment@clevelandcitycouncil.gov. The first 10 people to register speak, for "
                   "three minutes each, and Council tells you by email or phone if you're one of them. Registrations "
                   "and comments are public records."),
        "full_list_url": "https://cityofcleveland.legistar.com/Calendar.aspx",
    },
    "sea": {
        "code": "sea", "name": "Seattle City Council", "participation": "public_comment",
        "portal_url": "https://www.seattle.gov/council/meetings/public-comment",
        "participate_url": "https://www.seattle.gov/council/meetings/public-comment",
        "participate_label": "Sign up to speak",
        "how_to": ("To speak at a Seattle City Council meeting, sign up remotely or in person. The online form opens one "
                   "hour before a meeting and closes when its public comment period ends; remote speakers are emailed the "
                   "call-in details and get up to 2 minutes each, in order of sign-up. In person, sign the sheet inside "
                   "Council Chambers at least 15 minutes before the meeting. You can also email all nine councilmembers "
                   "at council@seattle.gov."),
        "full_list_url": "https://seattle.legistar.com/Calendar.aspx",
    },
    "bos": {
        "code": "bos", "name": "Boston City Council", "participation": "public_comment",
        "portal_url": "https://www.boston.gov/departments/city-council/how-testify-city-council-hearing",
        "participate_url": "https://www.boston.gov/departments/city-council/how-testify-city-council-hearing",
        "participate_label": "How to testify",
        "how_to": ("To testify at a Boston City Council committee hearing in person, arrive five minutes before the hearing "
                   "is called to sign up; most hearings are in the Iannella Chamber on the fifth floor of City Hall, and "
                   "you should bring 15 copies of any written material. To testify by video conference, email the "
                   "committee or the hearing liaison named on the hearing's public notice for a link. You can also email "
                   "or mail written testimony, naming the committee, the topic and the docket number if you have it."),
        "full_list_url": "https://boston.legistar.com/Calendar.aspx",
    },
    "den": {
        "code": "den", "name": "Denver City Council", "participation": "public_comment",
        "portal_url": "https://www.denvergov.org/Government/Agencies-Departments-Offices/Agencies-Departments-Offices-Directory/Denver-City-Council/Public-Input",
        "participate_url": "https://www.denvergov.org/Government/Agencies-Departments-Offices/Agencies-Departments-Offices-Directory/Denver-City-Council/Public-Input",
        "participate_label": "Sign up to speak",
        "how_to": ("To speak to the Denver City Council, register online or call 720-337-2000. Sign-up opens at 5 p.m. the "
                   "Thursday before and closes at 3 p.m. on the day for Monday public hearings and General Public Comment, "
                   "or one hour before a committee's public input session. You can speak in person in the Council Chambers "
                   "at 1437 Bannock Street, 4th floor, or by Zoom or phone, for 3 minutes. Written testimony for a public "
                   "hearing is due by 3 p.m. on the hearing day."),
        "full_list_url": "https://denver.legistar.com/Calendar.aspx",
    },
    "atx": {
        "code": "atx", "name": "Austin City Council", "participation": "public_comment",
        "portal_url": "https://www.austintexas.gov/services/participate-city-council-meeting",
        "participate_url": "https://www.austintexas.gov/services/participate-city-council-meeting",
        "participate_label": "Register to speak",
        "how_to": ("To speak on an item on an Austin City Council agenda, register online between 10 a.m. the Monday before "
                   "a regular meeting and noon the day before, to speak in person or by phone; in-person speakers can also "
                   "use the kiosks in the City Hall atrium until 45 minutes before the meeting. Each speaker gets at least "
                   "2 minutes per item. To speak at noon on a topic not on the agenda, register with the City Clerk 21 to "
                   "14 days ahead (online, at 512-974-2210 or in person); 10 speakers are taken, 3 minutes each."),
        "full_list_url": "https://austintexas.legistar.com/Calendar.aspx",
    },
    "mke": {
        "code": "mke", "name": "Milwaukee Common Council", "participation": "public_comment",
        "portal_url": "https://city.milwaukee.gov/cityclerk",
        "how_to": "Meetings of the Milwaukee Common Council and its standing committees are open to attend in person: the Council meets in the 3rd-floor chambers of City Hall, 200 E. Wells Street, and its committees in the 301 committee rooms. The city's website doesn't say how the public speaks or comments; each meeting's agenda on the Council's meeting calendar has its details.",
        "full_list_url": "https://milwaukee.legistar.com/Calendar.aspx",
    },
    "phx": {
        "code": "phx", "name": "Phoenix City Council", "participation": "public_comment",
        "portal_url": "https://www.phoenix.gov/administration/departments/cityclerk/programs-services/city-council-meetings/about.html",
        "participate_url": "https://www.phoenix.gov/content/dam/phoenix/cityclerksite/documents/council-support/hybrid%20council%20meetings%20-%20attendance%20options%20guide.pdf",
        "participate_label": "Request to speak",
        "how_to": "To speak at a Phoenix City Council meeting, submit a Request to Speak for the agenda item (or item 000 for Citizen Comments): online or by phone at 602-262-6001 at least 2 hours before the meeting, or at the kiosks in the Council Chambers or City Hall until the item is called. Citizen Comments run up to 30 minutes at the end of the formal meeting, three minutes per speaker; speakers on agenda items are asked to keep to about two minutes.",
        "full_list_url": "https://phoenix.legistar.com/Calendar.aspx",
    },
    "dal": {
        "code": "dal", "name": "Dallas City Council", "participation": "public_comment",
        "portal_url": "https://dallascityhall.com/government/citysecretary/Pages/default.aspx",
        "how_to": "To speak at a Dallas City Council meeting, sign up with the City Secretary's Office by calling (214) 670-3738 by 5 p.m. on the last regular business day before the meeting. Meetings are held by videoconference and in the Council Chambers on the 6th floor of City Hall, 1500 Marilla Street, and the public may attend either way.",
        "full_list_url": "https://cityofdallas.legistar.com/Calendar.aspx",
    },
    "sjc": {
        "code": "sjc", "name": "San José City Council", "participation": "public_comment",
        "portal_url": "https://sanjose.legistar.com/Calendar.aspx",
        "how_to": "To speak at a San José City Council meeting, fill out a Speaker's Card in the Chambers before the item is heard, or join by Zoom or phone and raise your hand when the Mayor calls the item; speakers usually get one minute, at the Chair's discretion. You can also send written comments through eComment on the Council's meeting calendar, or email city.clerk@sanjoseca.gov by 5 p.m. the day before the meeting.",
        "full_list_url": "https://sanjose.legistar.com/Calendar.aspx",
    },
    "oak": {
        "code": "oak", "name": "Oakland City Council", "participation": "public_comment",
        "portal_url": "https://oakland.legistar.com/Calendar.aspx",
        "how_to": "To speak at an Oakland City Council meeting, fill out a speaker card for each item: in person, give it to the City Clerk before the item is called; online, use the meeting's eComment link on the Council's meeting calendar to sign in to speak at least 24 hours before the meeting, and you're called on in Zoom. Items not on the agenda are heard during Open Forum at the end, and written eComments are taken until the meeting's scheduled start.",
        "full_list_url": "https://oakland.legistar.com/Calendar.aspx",
    },
    "nash": {
        "code": "nash", "name": "Nashville Metropolitan Council", "participation": "public_comment",
        "portal_url": "https://www.nashville.gov/departments/council/public-comment-period",
        "participate_url": "https://www.nashville.gov/departments/council/public-comment-period",
        "participate_label": "Public comment rules",
        "how_to": "To speak during the Metro Council's Public Comment Period, sign up in person outside the David Scobey Council Chamber (Historic Metro Courthouse, 2nd floor) between 5 and 6 p.m. on the day of the meeting, with proof of Tennessee residency. Each speaker gets up to two minutes, within 20 minutes in all at Council meetings (8 minutes at committee meetings, whose sign-up sheets go up 30 minutes before the start). Public hearing items need no sign-up but are in person only: line up at the podium when the Vice Mayor calls the hearing.",
        "full_list_url": "https://nashville.legistar.com/Calendar.aspx",
    },
    "sac": {
        "code": "sac", "name": "Sacramento City Council", "participation": "public_comment",
        "portal_url": "https://publiccomment.cityofsacramento.gov/",
        "participate_url": "https://publiccomment.cityofsacramento.gov/",
        "participate_label": "Register to speak",
        "how_to": "To speak at a Sacramento City Council meeting, register with the digital speaker slip on the City's Public Participation Hub once the agenda is published; it stays open until the staff presentation on the item ends. You can speak in person or, for City Council meetings, by phone, for two minutes per item on up to four items. Written comments go through the same hub and are filed in the record, not read aloud.",
        "full_list_url": "https://sacramento.legistar.com/Calendar.aspx",
    },
    "kc": {
        "code": "kc", "name": "Kansas City Council", "participation": "public_comment",
        "portal_url": "https://kansascity.legistar.com/Calendar.aspx",
        "how_to": "To testify on an ordinance in Kansas City, attend its council committee meeting in person or join by Zoom; public testimony is limited to 2 minutes. You can also email written testimony to public.testimony@kcmo.org, which the clerk adds to the public record.",
        "full_list_url": "https://kansascity.legistar.com/Calendar.aspx",
    },
    "cps": {
        "code": "cps", "name": "Chicago Board of Education", "participation": "public_comment",
        "portal_url": "https://www.cpsboe.org/meetings",
        "participate_url": "https://www.cpsboe.org/meetings/participation-guidelines",
        "participate_label": "How to sign up to speak",
        "how_to": ("To speak at a Chicago Board of Education meeting or committee meeting, register on cpsboe.org or by "
                   "phone at (773) 553-1600 during its 24-hour sign-up window (each meeting's page gives the exact "
                   "times, usually from 10:30 a.m. two days before to 10:30 a.m. the day before); a lottery then picks "
                   "the speakers, up to 30 at a Board meeting and 5 at a committee. You can speak in person or online. "
                   "Or send a written comment with the Board's Written Comments Form, from when the agenda is posted "
                   "until 5 p.m. the day after the meeting."),
        "full_list_url": "https://www.cpsboe.org/meetings",
    },
    "cta": {
        "code": "cta", "name": "Chicago Transit Board", "participation": "public_comment",
        "portal_url": "https://www.transitchicago.com/board/",
        "participate_url": "https://www.transitchicago.com/board/publiccommentprocess/",
        "participate_label": "How to sign up to speak",
        "how_to": ("To speak at a Chicago Transit Board meeting, send the Board Office the short speaker request form "
                   "before the meeting; you're confirmed once the office acknowledges it. Up to five people speak each "
                   "month, three minutes each, at the regular Board meeting (public comment for the Board's committees "
                   "is taken there too). Sign in at the second-floor Customer Service Desk, 567 W. Lake St., by 9:55 "
                   "a.m. that day."),
        "full_list_url": "https://www.transitchicago.com/board/notices-agendas-minutes/",
    },
    "cpd": {
        "code": "cpd", "name": "Chicago Park District Board", "participation": "public_comment",
        "portal_url": "https://chicagoparkdistrict.legistar.com/Calendar.aspx",
        "participate_url": "https://www.chicagoparkdistrict.com/speaking-board-meetings",
        "participate_label": "How to sign up to speak",
        "how_to": ("To speak at a Chicago Park District Board of Commissioners meeting, register in advance: sign-up "
                   "opens at noon the Friday before the meeting and closes at noon Monday, online or in person at the "
                   "Park District's headquarters, 4830 S. Western Ave. Each speaker has two minutes, within a 30-minute "
                   "public comment period. If you can't speak, write to the Board at commissioners@chicagoparkdistrict.com. "
                   "Public hearings and committee meetings follow the same rules, with their own sign-up days."),
        "full_list_url": "https://chicagoparkdistrict.legistar.com/Calendar.aspx",
    },
}

BILL_RE = re.compile(r"\b(HJR|SJR|HB|SB|HR|SR)\s*-?\s*(\d{1,5})\b", re.IGNORECASE)


# --------------------------------------------------------------------------- #
# network (thin, testable-around)
# --------------------------------------------------------------------------- #
# Incomplete certificate chains. ilga.gov (as of Nov 2026) sends only its own certificate and
# leaves out the intermediate that links it to a trusted root. Browsers download the missing
# intermediate from the address printed in the site's certificate (its "CA Issuers" field) and
# carry on; Python just refuses the site, so Illinois came back empty. We do what the browser
# does, without weakening anything (the same fix as Govbot's scripts/fetch_sponsor_photos.py):
#   1. read (never trust) the site's certificate to find that address,
#   2. download the intermediate from the certificate authority,
#   3. retry with Python's normal checks plus that one extra certificate, and partial-chain
#      trust OFF, so the chain must still reach a root the machine already trusts (a forged
#      "intermediate" fails) and the hostname is still checked.
# Only used after an "unable to get local issuer certificate" failure; any problem leaves the
# fetch failed, exactly as before.
_CA_ISSUERS_OID = b"\x06\x08\x2b\x06\x01\x05\x05\x07\x30\x02"   # id-ad-caIssuers
_MISSING_ISSUER = 20      # X509_V_ERR_UNABLE_TO_GET_ISSUER_CERT_LOCALLY
_aia_contexts = {}        # host -> verified SSLContext, or None when it can't be fixed


def ca_issuers_url(der):
    """The "CA Issuers" URL from a DER certificate's Authority Information Access
    extension (where to download the certificate that signed it), or None."""
    i = der.find(_CA_ISSUERS_OID + b"\x86")       # [6] uniformResourceIdentifier
    if i < 0:
        return None
    j = i + len(_CA_ISSUERS_OID) + 1
    if j >= len(der) or der[j] >= 0x80:            # URLs this short use the 1-byte length form
        return None
    url = der[j + 1:j + 1 + der[j]].decode("ascii", "replace")
    return url if url.startswith(("http://", "https://")) else None


def verified_context_with(intermediate_der):
    """Python's default verified TLS context plus one intermediate certificate, with
    partial-chain trust off so the intermediate is only a link, never a root of trust."""
    ctx = ssl.create_default_context()
    ctx.verify_flags &= ~getattr(ssl, "VERIFY_X509_PARTIAL_CHAIN", 0)
    ctx.load_verify_locations(cadata=ssl.DER_cert_to_PEM_cert(intermediate_der))
    return ctx


def _peer_leaf_der(host, timeout):
    """The server's own certificate, read without verifying it: used only to find the
    CA Issuers address, never to trust or download anything from this connection."""
    peek = ssl.create_default_context()
    peek.check_hostname = False
    peek.verify_mode = ssl.CERT_NONE
    proxy = urllib.request.getproxies().get("https")
    if proxy and not urllib.request.proxy_bypass(host):
        pp = urllib.parse.urlsplit(proxy)
        conn = http.client.HTTPSConnection(pp.hostname, pp.port or 80, timeout=timeout, context=peek)
        conn.set_tunnel(host, 443)
    else:
        conn = http.client.HTTPSConnection(host, 443, timeout=timeout, context=peek)
    try:
        conn.connect()
        return conn.sock.getpeercert(binary_form=True)
    finally:
        conn.close()


def _aia_context(host, timeout):
    if host in _aia_contexts:
        return _aia_contexts[host]
    ctx = None
    try:
        url = ca_issuers_url(_peer_leaf_der(host, timeout) or b"")
        if url:
            with urllib.request.urlopen(url, timeout=timeout) as r:  # noqa: S310 - CA's published cert
                data = r.read(65536)
            if data.startswith(b"-----BEGIN CERTIFICATE"):
                data = ssl.PEM_cert_to_DER_cert(data.decode("ascii", "replace"))
            if data[:1] == b"\x30":                 # a DER certificate (PKCS#7 bundles aren't handled)
                ctx = verified_context_with(data)
    except OSError as exc:  # a network blip: don't remember it, so the next request retries
        print(f"warning: could not complete the certificate chain for {host}: {exc}", file=sys.stderr)
        return None
    except Exception as exc:  # noqa: BLE001 - fail-soft
        print(f"warning: could not complete the certificate chain for {host}: {exc}", file=sys.stderr)
    _aia_contexts[host] = ctx
    return ctx


def _open(req, timeout):
    """urlopen, plus the browser-style missing-intermediate fallback above."""
    try:
        return urllib.request.urlopen(req, timeout=timeout)  # noqa: S310 - https APIs
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", None)
        host = urllib.parse.urlsplit(req.full_url).hostname
        if not (isinstance(reason, ssl.SSLCertVerificationError)
                and reason.verify_code == _MISSING_ISSUER and host):
            raise
        ctx = _aia_context(host, timeout)
        if ctx is None:
            raise
        opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx))
        return opener.open(req, timeout=timeout)


def fetch_text(url, timeout=FETCH_TIMEOUT, extra_headers=None):
    """GET a URL, returning the body text or None on any failure."""
    headers = {
        "user-agent": UA,
        "accept": "application/json,text/xml,application/xml,text/html;q=0.9,*/*;q=0.8",
        "accept-language": "en-US,en;q=0.9",
    }
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(url, headers=headers)
    try:
        with _open(req, timeout) as resp:
            if resp.status != 200:
                return None
            return resp.read().decode("utf-8", "replace")
    except Exception as err:  # network, TLS, timeout, decode — all non-fatal
        print(f"warning: fetch failed {url}: {err}", file=sys.stderr)
        return None


def fetch_text_headers(url, extra_headers, timeout=FETCH_TIMEOUT):
    """fetch_text with extra request headers (some APIs want a version header)."""
    return fetch_text(url, timeout=timeout, extra_headers=extra_headers)


# --------------------------------------------------------------------------- #
# shared helpers
# --------------------------------------------------------------------------- #
def extract_bill_ids(text):
    """Compact bill ids referenced in a subject/agenda line, de-duplicated."""
    seen = {}
    for m in BILL_RE.finditer(text or ""):
        seen[f"{m.group(1).upper()}{int(m.group(2))}"] = None
    return list(seen)


def join_location(*parts):
    return " · ".join(p.strip() for p in parts if p and p.strip())


# --------------------------------------------------------------------------- #
# Illinois — ilga.gov Hearings JSON API
# --------------------------------------------------------------------------- #
def il_hearings_url(chamber, begin, end):
    cid = "h" if chamber == "house" else "s"
    return (f"https://ilga.gov/API/Hearings/GetHearingsListByRange"
            f"?ChamberId={cid}&GaId={IL_GA_ID}"
            f"&BeginDate={begin:%-m/%-d/%Y}&EndDate={end:%-m/%-d/%Y}")


def il_bill_status_url(bill_id):
    """The official Bill Status page for a bill — a reliable, always-200 page
    that carries the working "Witness Slips" button. We link here rather than
    to the WitnessSlips deep link, which returns an error page (HTTP 500) when
    hit directly without a live session."""
    m = re.match(r"([A-Z]+)(\d+)", bill_id)
    if not m:
        return "https://my.ilga.gov/"
    doctype, num = m.group(1), m.group(2)
    return (f"https://ilga.gov/legislation/BillStatus"
            f"?DocTypeID={doctype}&DocNum={num}"
            f"&GAID={IL_GA_ID}&SessionID={IL_SESSION_ID}")


def il_slips_scrape_url(bill_id):
    """The witness-slip totals page (used only for best-effort count scraping,
    an opt-in step). It is not linked to users because it 500s when opened
    directly; see il_bill_status_url for the user-facing link."""
    m = re.match(r"([A-Z]+)(\d+)", bill_id)
    if not m:
        return "https://my.ilga.gov/"
    doctype, num = m.group(1), m.group(2)
    return (f"https://ilga.gov/Legislation/BillStatus/WitnessSlips"
            f"?GAID={IL_GA_ID}&DocNum={num}&DocTypeID={doctype}"
            f"&LegId=0&SessionID={IL_SESSION_ID}")


def il_details_url(chamber, committee_id, hearing_id):
    seg = "House" if chamber == "house" else "Senate"
    return f"https://ilga.gov/{seg}/hearings/details/{committee_id}/{hearing_id}"


def _il_time_to_iso(raw):
    """'8/31/2026 10:00 AM' -> '2026-08-31T10:00:00' (naive local), else None."""
    for fmt in ("%m/%d/%Y %I:%M %p", "%m/%d/%Y %I:%M:%S %p", "%m/%d/%Y"):
        try:
            return datetime.strptime(raw.strip(), fmt).strftime("%Y-%m-%dT%H:%M:%S")
        except (ValueError, AttributeError):
            continue
    return None


def parse_il_hearings(json_text, chamber):
    """Pure: normalize ilga.gov hearings JSON for one chamber into records."""
    try:
        rows = json.loads(json_text)
    except (json.JSONDecodeError, TypeError):
        return []
    if not isinstance(rows, list):
        return []
    out = []
    for r in rows:
        hearing_id = str(r.get("hearingID") or r.get("HearingID") or "")
        committee_id = str(r.get("committeeID") or r.get("CommitteeID") or "")
        if not hearing_id or not committee_id:
            continue
        subject = str(r.get("subjectMatter") or r.get("SubjectMatter") or "")
        committee = str(r.get("longDescription") or r.get("LongDescription")
                        or "Committee")
        text_line = str(r.get("textLine") or r.get("TextLine") or "")
        canceled = "cancel" in text_line.lower() or "cancel" in subject.lower()
        raw_when = str(r.get("scheduledDateTime") or r.get("ScheduledDateTime") or "")
        location = join_location(r.get("room") or r.get("Room") or "",
                                 r.get("building") or r.get("Building") or "",
                                 r.get("city") or r.get("City") or "")
        bills = [{"id": bid, "slips": None, "url": il_bill_status_url(bid)}
                 for bid in extract_bill_ids(subject + " " + committee)]
        out.append({
            "id": f"il-{chamber}-{committee_id}-{hearing_id}",
            "jurisdiction": "il",
            "chamber": chamber,
            "committee": committee,
            "title": subject,
            "scheduled_iso": _il_time_to_iso(raw_when),
            "scheduled_display": raw_when,
            "timezone": "America/Chicago",
            "location": location,
            "status": "canceled" if canceled else "scheduled",
            "bills": bills,
            "details_url": il_details_url(chamber, committee_id, hearing_id),
            "witness_slip_url": (bills[0]["url"] if bills
                                 else il_details_url(chamber, committee_id, hearing_id)),
            "source": "ilga.gov",
        })
    return out


def parse_slip_counts(html):
    """Pure, best-effort: aggregate proponent/opponent/no-position counts from a
    witness-slip page, or None when the page is an error / has no counts."""
    if not html or "General Assembly - Error" in html:
        return None
    def n(label):
        m = re.search(label + r"\s*:?\s*([\d,]+)", html, re.IGNORECASE)
        return int(m.group(1).replace(",", "")) if m else None
    prop, opp, none = n("Proponents?"), n("Opponents?"), n("No Position")
    if prop is None and opp is None and none is None:
        return None
    return {"proponents": prop or 0, "opponents": opp or 0, "no_position": none or 0}


def fetch_il(begin, end, with_slips):
    hearings = []
    for chamber in ("house", "senate"):
        text = fetch_text(il_hearings_url(chamber, begin, end))
        if text:
            hearings.extend(parse_il_hearings(text, chamber))
    if with_slips:
        enrich_il_slips(hearings)
    return hearings


def enrich_il_slips(hearings):
    """Best-effort: fill slip counts for bills of non-canceled hearings only,
    bounded and parallel. Failures leave slips as None (the schema allows it)."""
    targets = []
    for h in hearings:
        if h["status"] == "canceled":
            continue
        for b in h["bills"]:
            targets.append(b)
    if not targets:
        return
    def one(bill):
        html = fetch_text(il_slips_scrape_url(bill["id"]))
        counts = parse_slip_counts(html) if html else None
        if counts:
            bill["slips"] = counts
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(one, targets[:60]))  # cap: be polite to ilga.gov


# --------------------------------------------------------------------------- #
# Washington — leg.wa.gov CommitteeMeetingService (SOAP/XML)
# --------------------------------------------------------------------------- #
WA_NS = "{http://WSLWebServices.leg.wa.gov/}"


def _wa_text(el, tag):
    child = el.find(WA_NS + tag)
    return (child.text or "").strip() if child is not None and child.text else ""


def wa_meetings_url(begin, end):
    return ("https://wslwebservices.leg.wa.gov/CommitteeMeetingService.asmx/"
            f"GetCommitteeMeetings?beginDate={begin:%Y-%m-%d}&endDate={end:%Y-%m-%d}")


def wa_items_url(agenda_id):
    return ("https://wslwebservices.leg.wa.gov/CommitteeMeetingService.asmx/"
            f"GetCommitteeMeetingItems?agendaId={agenda_id}")


def wa_chamber(agency):
    a = (agency or "").lower()
    if "senate" in a:
        return "senate"
    if "house" in a:
        return "house"
    return "other"


def parse_wa_meetings(xml_text):
    """Pure: normalize a GetCommitteeMeetings XML body into records (no bills)."""
    try:
        root = ET.fromstring(xml_text)
    except (ET.ParseError, TypeError):
        return []
    out = []
    for m in root.findall(WA_NS + "CommitteeMeeting"):
        agenda_id = _wa_text(m, "AgendaId")
        if not agenda_id:
            continue
        agency = _wa_text(m, "Agency")
        committee, committee_id = "Committee", ""
        committees = m.find(WA_NS + "Committees")
        if committees is not None:
            first = committees.find(WA_NS + "Committee")
            if first is not None:
                committee = _wa_text(first, "Name") or committee
                committee_id = _wa_text(first, "Id")
        when = _wa_text(m, "Date")  # already ISO-naive local
        canceled = _wa_text(m, "Cancelled").lower() == "true"
        location = join_location(_wa_text(m, "Room"), _wa_text(m, "Building"),
                                 _wa_text(m, "City"))
        notes = _wa_text(m, "Notes")
        chamber = wa_chamber(agency)
        out.append({
            "id": f"wa-{chamber}-{agenda_id}",
            "jurisdiction": "wa",
            "chamber": chamber,
            "committee": committee,
            "title": notes or f"{agency} · {committee}",
            "scheduled_iso": when or None,
            "scheduled_display": when,
            "timezone": "America/Los_Angeles",
            "location": location,
            "status": "canceled" if canceled else "scheduled",
            "bills": [],
            "details_url": f"https://app.leg.wa.gov/committeeschedules/Home/Agenda/{agenda_id}",
            "witness_slip_url": None,  # set by wa_attach_bills once the agenda is known
            "source": "leg.wa.gov",
            "_agenda_id": agenda_id,
            "_signin": (agency, committee_id),
        })
    return out


def wa_signin_url(agency, committee_id, agenda_id):
    """Committee Sign-In (CSI) opened on this exact meeting: CSI preselects the
    committee + meeting from these query parameters and lists its bills to sign in
    on. Its meeting ids are the web service's AgendaId and its committee ids the
    web service's Committee Id (checked against live CSI, 2026-10). None when CSI
    has no tab for the agency (CSI has Senate / House / Joint)."""
    if agency not in ("Senate", "House", "Joint") or not committee_id or not agenda_id:
        return None
    return (f"https://app.leg.wa.gov/csi/{agency}"
            f"?selectedCommittee={committee_id}&selectedMeeting={agenda_id}")


def wa_attach_bills(m, bill_ids):
    """Attach the agenda's bills and the sign-in link. Only a meeting with a public
    hearing on bills takes sign-in testimony; interim work sessions aren't listed in
    CSI at all, so they get no sign-in link (the agenda page stays linked)."""
    m["bills"] = wa_bills(bill_ids, m)
    if m["bills"]:
        m["witness_slip_url"] = wa_signin_url(*m["_signin"], m["_agenda_id"])
    m.pop("_agenda_id", None)
    m.pop("_signin", None)
    return m


def parse_wa_items(xml_text):
    """Pure: bill ids on a committee-meeting agenda."""
    try:
        root = ET.fromstring(xml_text)
    except (ET.ParseError, TypeError):
        return []
    ids = {}
    for item in root.findall(WA_NS + "CommitteeMeetingItem"):
        htype = (_wa_text(item, "HearingTypeDescription")
                 or _wa_text(item, "HearingType"))
        # Skip pure work sessions (not a public-testimony hearing).
        if htype and "work session" in htype.lower() and "public" not in htype.lower():
            continue
        bill = _wa_text(item, "BillId").replace(" ", "").upper()
        if bill:
            ids[bill] = None
    return list(ids)


def wa_bill_url(bill_id, year):
    """Official Washington bill-summary page for a bill id (e.g. HB1234)."""
    m = re.match(r"([A-Z]+)(\d+)", bill_id)
    if not m:
        return None  # the page falls back to the meeting's agenda
    return (f"https://app.leg.wa.gov/billsummary?BillNumber={m.group(2)}"
            f"&Year={year}&Initiative=false")


def _wa_year(hearing):
    iso = hearing.get("scheduled_iso") or ""
    return iso[:4] if iso[:4].isdigit() else "2025"


def wa_bills(ids, hearing):
    year = _wa_year(hearing)
    return [{"id": bid, "slips": None, "url": wa_bill_url(bid, year)} for bid in ids]


def fetch_wa(begin, end):
    text = fetch_text(wa_meetings_url(begin, end))
    if not text:
        return []
    meetings = parse_wa_meetings(text)  # keep canceled too; flagged in status
    def items(m):
        xml = fetch_text(wa_items_url(m["_agenda_id"]))
        wa_attach_bills(m, parse_wa_items(xml) if xml else [])
    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(items, meetings))
    return meetings


# --------------------------------------------------------------------------- #
# Massachusetts — malegislature.gov Hearings JSON API
# --------------------------------------------------------------------------- #
# MA publishes a keyless JSON API. GET /api/Hearings lists every hearing of the
# current General Court as {EventId} stubs, ordered newest-scheduled first, so
# upcoming hearings cluster at the front. GET /api/Hearings/<id> returns the full
# record: committee, datetime (naive Eastern), location, and the bills on each
# agenda. We scan a bounded prefix of the list and keep the near-future ones.
MA_LIST_URL = "https://malegislature.gov/api/Hearings"
# Detail requests to pull from the (long, historical) list. Upcoming hearings sit
# at the top; a generous prefix catches them all while bounding the request count.
MA_SCAN_LIMIT = 150


def ma_detail_url(event_id):
    return f"https://malegislature.gov/api/Hearings/{event_id}"


def ma_hearing_page_url(event_id):
    return f"https://malegislature.gov/Events/Hearings/Detail/{event_id}"


def ma_bill_url(bill_number, general_court):
    return f"https://malegislature.gov/Bills/{general_court}/{bill_number}"


def _ma_chamber(name, code):
    """House / Senate / Joint from the committee name, falling back to the
    committee-code prefix (H/S/J), else 'other'."""
    text = (name or "").lower()
    if "joint" in text:
        return "joint"
    if "house" in text:
        return "house"
    if "senate" in text:
        return "senate"
    return {"J": "joint", "H": "house", "S": "senate"}.get((code or "")[:1].upper(), "other")


def _ma_location(loc):
    """A location a reader can act on: "Room 428A · 24 Beacon Street · Boston, MA"
    rather than a bare "428A · Boston". A room number/code is labeled "Room" so it
    reads as one; the State House street address and state are folded in from the
    API so the room isn't context-free."""
    if not isinstance(loc, dict):
        return ""
    room = (loc.get("LocationName") or "").strip()
    if room and room[0].isdigit():  # "428A"/"437" -> "Room 428A"; leave "Virtual …"
        room = "Room " + room
    city_state = ", ".join(p for p in [(loc.get("City") or "").strip(),
                                       (loc.get("State") or "").strip()] if p)
    return join_location(room, (loc.get("AddressLine1") or "").strip(), city_state)


def parse_ma_hearing_list(json_text):
    """Pure: ordered event ids from the /api/Hearings stub list."""
    try:
        rows = json.loads(json_text)
    except (json.JSONDecodeError, TypeError):
        return []
    ids = []
    for r in rows if isinstance(rows, list) else []:
        eid = r.get("EventId") if isinstance(r, dict) else None
        if eid is not None:
            ids.append(eid)
    return ids


def parse_ma_hearing(json_text):
    """Pure: normalize one /api/Hearings/<id> detail into a hearing record, or
    None when the body isn't a usable hearing object. Tolerates the null-heavy
    records the API returns for stub/placeholder events."""
    try:
        d = json.loads(json_text)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(d, dict) or d.get("EventId") is None:
        return None
    host = d.get("HearingHost") or {}
    code = host.get("CommitteeCode")
    general_court = host.get("GeneralCourtNumber")
    name = d.get("Name") or ""
    chamber = _ma_chamber(name, code)
    when = d.get("StartTime") or d.get("EventDate") or ""
    when = when.strip() if isinstance(when, str) else ""
    location = _ma_location(d.get("Location"))
    canceled = str(d.get("Status") or "").lower() == "canceled"
    # Bills: every document on every agenda, de-duplicated, normalized (H5516),
    # with the bill's title (MA is not in govbot's dataset, so the name shown next
    # to the number comes from MA's own feed rather than govbot enrichment).
    bills_by_num = {}
    for agenda in d.get("HearingAgendas") or []:
        for doc in (agenda or {}).get("DocumentsInAgenda") or []:
            num = str((doc or {}).get("BillNumber") or "").replace(" ", "").upper()
            if not num or num in bills_by_num:
                continue
            gc = (doc or {}).get("GeneralCourtNumber") or general_court or 194
            bill = {"id": num, "slips": None, "url": ma_bill_url(num, gc)}
            title = str((doc or {}).get("Title") or "").strip()
            if title:
                bill["title"] = title
            bills_by_num[num] = bill
    bills = list(bills_by_num.values())
    return {
        "id": f"ma-{chamber}-{d['EventId']}",
        "jurisdiction": "ma",
        "chamber": chamber,
        "committee": name or "Committee",
        "title": (d.get("Description") or name or "").strip(),
        "scheduled_iso": when or None,
        "scheduled_display": when,
        "timezone": "America/New_York",
        "location": location,
        "status": "canceled" if canceled else "scheduled",
        "bills": bills,
        "details_url": ma_hearing_page_url(d["EventId"]),
        # Written testimony is submitted on the hearing's own page (its "Submit
        # testimony" form), so that page is the participation link.
        "witness_slip_url": ma_hearing_page_url(d["EventId"]),
        "source": "malegislature.gov",
    }


def fetch_ma(begin, end):
    """Live: pull the hearing list, fetch a bounded prefix of details in parallel,
    and keep those in the [begin, end] window. The MA API has no date filter, so
    we bound client-side; fail-soft — a missed detail drops only that hearing."""
    listing = fetch_text(MA_LIST_URL)
    if not listing:
        return []
    ids = parse_ma_hearing_list(listing)[:MA_SCAN_LIMIT]
    if not ids:
        return []
    lo, hi = begin.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d")

    def one(eid):
        text = fetch_text(ma_detail_url(eid))
        return parse_ma_hearing(text) if text else None

    out = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        for rec in pool.map(one, ids):
            if not rec:
                continue
            day = (rec.get("scheduled_iso") or "")[:10]
            # Keep undated (can't prove past) and anything inside the window;
            # assemble() also drops past hearings, but bounding the far side here
            # keeps months-out hearings out of the near-future feed.
            if not day or lo <= day <= hi:
                out.append(rec)
    return out


# --------------------------------------------------------------------------- #
# Alaska — akleg.gov BASIS meetings JSON API
# --------------------------------------------------------------------------- #
# Alaska's BASIS service returns every committee meeting of a legislature as one
# keyless JSON document (committee, date/time, room, chamber, status). There is
# no bill agenda in the list, so Alaska hearings carry no bills — the reliable
# signal is the meeting itself plus the public-testimony (POM) link. The session
# number identifies the two-year legislature and must be bumped each biennium
# (34 = 2025-2026), the same maintenance step as Illinois's GA id.
AK_SESSION = "34"
AK_MEETINGS_URL = (f"https://www.akleg.gov/publicservice/basis/meetings"
                   f"?session={AK_SESSION}&json=true")
# BASIS asks callers to send a version header; it still serves data without one,
# but sending it avoids the deprecation warning.
AK_HEADERS = {"X-Alaska-Legislature-Basis-Version": "1.4"}


def _ak_title_case(name):
    """akleg publishes committee names in all caps ("LEGISLATIVE COUNCIL"); make
    them readable while leaving short all-cap tokens (<=3 chars, e.g. an acronym)
    alone."""
    def fix(w):
        return w if len(w) <= 3 and w.isalpha() else w.capitalize()
    return " ".join(fix(w) for w in (name or "").split())


def _ak_chamber(sponsor_type, chamber):
    if "joint" in (sponsor_type or "").lower():
        return "joint"
    return {"H": "house", "S": "senate"}.get((chamber or "").upper(), "other")


def ak_meeting_detail_url(raw_url):
    """The meeting's own akleg detail page. BASIS gives an http URL with spaces
    in the query (e.g. 'HRES 2026-09-10 13:00:00'); serve it as https and encode
    the spaces so the link works."""
    if not raw_url:
        return "https://www.akleg.gov/"
    return raw_url.replace("http://", "https://").replace(" ", "%20")


# akleg abbreviates the meeting room. Expand only the unambiguous ones so a
# reader isn't left decoding "ANCH LIO … Rm"; committee-room names (BARNES 124,
# SENATE FINANCE 532 — rooms in the Juneau Capitol) are already words and pass
# through untouched.
_AK_LOC_TERMS = [
    ("ANCH LIO", "Anchorage Legislative Information Office"),
    ("FBX LIO", "Fairbanks Legislative Information Office"),
    ("JNU LIO", "Juneau Legislative Information Office"),
    ("LIO", "Legislative Information Office"),
    ("Conf Rm", "Conference Room"),
    ("Rm", "Room"),
]


def _ak_location(raw):
    s = (raw or "").strip()
    for abbr, full in _AK_LOC_TERMS:
        s = re.sub(r"\b" + re.escape(abbr) + r"\b", full, s)
    return s


def parse_ak_meetings(json_text):
    """Pure: normalize the BASIS meetings document into hearing records within the
    current legislature. De-duplicates a joint committee that BASIS lists once per
    chamber (same sponsor/date/time), and skips rows with no date."""
    try:
        doc = json.loads(json_text)
    except (json.JSONDecodeError, TypeError):
        return []
    meetings = ((doc or {}).get("Basis") or {}).get("Meetings") or []
    out, seen = [], set()
    for m in meetings if isinstance(meetings, list) else []:
        if not isinstance(m, dict):
            continue
        date = (m.get("MeetingDate") or "").strip()
        if not date:
            continue
        chamber = _ak_chamber(m.get("SponsorType"), m.get("Chamber"))
        sponsor = (m.get("MeetingSponsor") or "").strip()
        time = (m.get("MeetingTime") or "").strip()
        # A joint committee is published once per chamber — collapse to one.
        dedup_chamber = "joint" if chamber == "joint" else (m.get("Chamber") or "")
        key = (sponsor, date, time, dedup_chamber)
        if key in seen:
            continue
        seen.add(key)
        iso = f"{date}T{time}" if time else date
        out.append({
            "id": f"ak-{chamber}-{sponsor}-{date}-{time}".replace(":", "").replace(" ", ""),
            "jurisdiction": "ak",
            "chamber": chamber,
            "committee": _ak_title_case(m.get("MeetingTitle")) or "Committee",
            "title": (m.get("MeetingChangeText") or "").strip(),
            "scheduled_iso": iso or None,
            "scheduled_display": iso,
            "timezone": "America/Anchorage",
            "location": _ak_location(m.get("Location")),
            "status": "canceled" if m.get("MeetingCanceled") else "scheduled",
            "bills": [],
            "details_url": ak_meeting_detail_url(m.get("Url")),
            # Alaska's only comment tool is its general POMS form (no per-meeting
            # form), so the row's one link is the meeting's own page instead.
            "witness_slip_url": None,
            "source": "akleg.gov",
        })
    return out


def fetch_ak(begin, end):
    """Live: one request for the session's meetings, filtered to the window.
    Fail-soft: no data yields no Alaska hearings, never an error."""
    text = fetch_text_headers(AK_MEETINGS_URL, AK_HEADERS)
    if not text:
        return []
    lo, hi = begin.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d")
    return [m for m in parse_ak_meetings(text)
            if not (m.get("scheduled_iso") or "")[:10]
            or lo <= m["scheduled_iso"][:10] <= hi]


# --------------------------------------------------------------------------- #
# Chicago City Council — council and committee meetings, from the City Clerk
# --------------------------------------------------------------------------- #
# The City Clerk's eLMS has a keyless, documented public API
# (api.chicityclerkelms.chicago.gov/swagger.json). /meeting-agenda lists every
# meeting; a committee meeting's "comment" carries its written public comment
# deadline (and, for a formal public hearing, its subject), and its "Notice"
# file says where to send written comments. One request per run.
CHI_API = "https://api.chicityclerkelms.chicago.gov/meeting-agenda"
CHI_MEETING_PAGE = "https://chicityclerkelms.chicago.gov/Meeting/?meetingId="


def chi_meetings_url(begin):
    q = {"filter": f"date gt {begin.strftime('%Y-%m-%dT00:00:00Z')}",
         "sort": "date asc", "top": "200"}
    return CHI_API + "?" + urllib.parse.urlencode(q)


def _chi_local(iso_utc):
    """'2026-11-30T16:30:00+00:00' -> naive Chicago wall-clock ISO, the shape the
    page and feeds expect (no offset applied)."""
    from zoneinfo import ZoneInfo
    try:
        dt = datetime.fromisoformat((iso_utc or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(ZoneInfo("America/Chicago")).strftime("%Y-%m-%dT%H:%M:%S")


# "Written Public Comment Deadline: November 27, 2026, 10:30 AM" (the comma after
# the day is sometimes missing; "Written" sometimes is too).
_CHI_DEADLINE = re.compile(
    r"(?:Written\s+)?Public\s+Comment\s+Deadline:\s*([A-Z][a-z]+\s+\d{1,2},?\s+\d{4}),?"
    r"\s+(\d{1,2}:\d{2}\s*[AP]\.?M\.?)\.?", re.IGNORECASE)


def chi_comment_deadline(text):
    """Pure: (deadline as naive Chicago ISO or None, text with that sentence removed)."""
    m = _CHI_DEADLINE.search(text or "")
    if not m:
        return None, (text or "").strip()
    day = re.sub(r",", "", m.group(1))
    clock = re.sub(r"[.\s]", "", m.group(2)).upper()
    try:
        iso = datetime.strptime(f"{day} {clock}", "%B %d %Y %I:%M%p").strftime("%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return None, (text or "").strip()
    rest = (text[:m.start()] + " " + text[m.end():]).strip()
    return iso, re.sub(r"\s+", " ", rest).strip()


def parse_chi_meetings(json_text):
    """Pure: eLMS /meeting-agenda JSON -> hearing records. Rows without an id or
    date are skipped; a canceled meeting is kept and flagged."""
    try:
        doc = json.loads(json_text)
    except (json.JSONDecodeError, TypeError):
        return []
    rows = (doc or {}).get("data") if isinstance(doc, dict) else None
    out = []
    for m in rows if isinstance(rows, list) else []:
        if not isinstance(m, dict) or not m.get("meetingId"):
            continue
        local = _chi_local(m.get("date"))
        if not local:
            continue
        status = (m.get("status") or "").lower()
        deadline, subject = chi_comment_deadline(re.sub(r"\s+", " ", m.get("comment") or ""))
        rec = {
            "id": f"chi-{m['meetingId'].lower()}",
            "jurisdiction": "chi",
            "chamber": "other",
            "committee": (m.get("body") or "City Council").strip(),
            "title": subject,
            "scheduled_iso": local,
            "scheduled_display": local,
            "timezone": "America/Chicago",
            "location": re.sub(r"\s+", " ", m.get("location") or "").strip(),
            "status": "canceled" if "cancel" in status else "scheduled",
            "bills": [],
            "details_url": CHI_MEETING_PAGE + urllib.parse.quote(m["meetingId"]),
            # The meeting's Notice (how and by when to comment) is shown on the Clerk's meeting page; the
            # file itself is stored as application/octet-stream, so a link to it only downloads. Not linked.
            "witness_slip_url": None,
            "source": "chicityclerkelms.chicago.gov",
        }
        if deadline:
            rec["comment_deadline"] = deadline
        out.append(rec)
    return out


# A committee's agenda is published as a PDF a few days before the meeting (the API's
# own agenda list is empty for almost every committee meeting). Committees lay their
# agendas out differently ("1. (O2026-0029491) Sale of ...", "[O2026-0028871]", tables
# of permit orders), but every item carries the Clerk's record number, so we take those,
# in agenda order, each once. Govbot's own Chicago record supplies each item's title and
# topics. The full City Council agenda runs to ~650 items, so only committee agendas are
# read, at most CHI_AGENDA_MAX items each.
CHI_AGENDA_MAX = 40
_CHI_RECORD = re.compile(r"\b(?:SO|SR|SOr|SA|SCL|O|R|Or|A|CL|F)20\d\d-\d{7}\b")


def parse_chi_agenda_text(text):
    """Pure: an agenda PDF's text -> bills [{id, url}] in agenda order, each once."""
    out, seen = [], set()
    for rid in _CHI_RECORD.findall(text or ""):
        if rid not in seen:
            seen.add(rid)
            out.append({"id": rid, "url": None})
            if len(out) >= CHI_AGENDA_MAX:
                break
    return out


def chi_agenda_pdfs(json_text):
    """Pure: eLMS /meeting-agenda JSON -> {hearing id: agenda PDF URL} for committee meetings."""
    try:
        rows = (json.loads(json_text) or {}).get("data") or []
    except (json.JSONDecodeError, TypeError, AttributeError):
        return {}
    out = {}
    for m in rows if isinstance(rows, list) else []:
        if not isinstance(m, dict) or not m.get("meetingId") or (m.get("body") or "") == "City Council":
            continue
        pdf = next((f.get("path") for f in m.get("files") or [] if isinstance(f, dict)
                    and f.get("attachmentType") == "Agenda" and str(f.get("path", "")).startswith("https://")), None)
        if pdf:
            out[f"chi-{m['meetingId'].lower()}"] = pdf
    return out


def pdf_text(url):
    """Live: download a PDF and extract its text with pdftotext (poppler, a system tool,
    as Govbot's pipeline uses). Fail-soft: no tool or no file gives ''."""
    if not shutil.which("pdftotext"):
        return ""
    try:
        with _open(urllib.request.Request(url, headers={"User-Agent": UA}), FETCH_TIMEOUT) as r:
            data = r.read(20_000_000)
        return subprocess.run(["pdftotext", "-layout", "-", "-"], input=data, capture_output=True,
                              timeout=60, check=False).stdout.decode("utf-8", "replace")
    except Exception:  # noqa: BLE001 - fail-soft: a missing agenda just means no bills
        return ""


def fetch_chi(begin, end):
    """Live: one request for meetings after `begin`, kept to the window, then each
    posted committee agenda read for the items on it. Fail-soft: no data yields no
    Chicago meetings (or no bills), never an error."""
    text = fetch_text(chi_meetings_url(begin))
    if not text:
        return []
    hi = end.strftime("%Y-%m-%d")
    meetings = [m for m in parse_chi_meetings(text) if m["scheduled_iso"][:10] <= hi]
    pdfs = chi_agenda_pdfs(text)
    with ThreadPoolExecutor(max_workers=4) as pool:
        texts = dict(zip([m["id"] for m in meetings if m["id"] in pdfs],
                         pool.map(pdf_text, [pdfs[m["id"]] for m in meetings if m["id"] in pdfs])))
    for m in meetings:
        m["bills"] = parse_chi_agenda_text(texts.get(m["id"], ""))
    return meetings


# --------------------------------------------------------------------------- #
# USA (Federal) — rules open for public comment, from the Federal Register
# --------------------------------------------------------------------------- #
# Federal "hearings" are open public-comment periods on proposed (and some final)
# rules. The Federal Register's public API (federalregister.gov/developers) is
# keyless and lists every published document whose comment period is still open;
# most carry a Regulations.gov "comment on" link straight to that rule's comment
# form. One request per run. Fail-soft: no data yields no federal rows, never
# placeholders.
FR_API = "https://www.federalregister.gov/api/v1/documents.json"
FR_FIELDS = ("title", "comments_close_on", "comment_url", "agency_names",
             "html_url", "document_number", "type")


RULE_TYPES = ("PRORULE", "RULE")
NOTICE_TYPES = ("NOTICE",)


def fr_open_for_comment_url(today, types):
    """Documents of `types` published by `today` (a date) whose comment period
    hasn't closed: proposed rules + rules, or notices (~800, fetched separately)."""
    q = [("per_page", "1000"), ("order", "newest"),
         ("conditions[comment_date][gte]", f"{today:%Y-%m-%d}"),
         ("conditions[publication_date][lte]", f"{today:%Y-%m-%d}")]
    q += [("conditions[type][]", t) for t in types]
    q += [("fields[]", f) for f in FR_FIELDS]
    return FR_API + "?" + urllib.parse.urlencode(q)


# Notices are announcements that ask for comments without being a rule. Each is put in
# one plain-language kind by its title (first match wins, so "…Information Collection…;
# Comment Request" is paperwork, not a request for ideas). Order = display order.
NOTICE_CATEGORIES = [
    ("rfi", "Requests for ideas & information",
     r"request for (information|comments?|input|public comment|nominations)|requests? for comment"
     r"|\bRFI\b|advance notice|petition for rulemaking|solicitation of (comments|input)"),
    ("environment", "Environment & wildlife reviews",
     r"environmental (impact|assessment)|\bNEPA\b|endangered|threatened species|habitat"
     r"|resource management plan|land use plan|wild(life|erness)"),
    ("permits", "Permits, licenses & approvals",
     r"permit|licens|application|approval|exemption|waiver|authoriz|certificat|registration|petition"),
    ("meetings", "Meetings & listening sessions",
     r"\bmeetings?\b|public hearing|listening session|webinar|workshop"),
    ("privacy", "Privacy & government records", r"privacy act|systems? of records"),
    ("paperwork", "Forms & paperwork reviews",
     r"information collection|paperwork reduction|submission for (omb|office of management)"
     r"|omb review|proposed (data )?collection|previously approved collection"),
]
NOTICE_OTHER = ("other", "Other notices")
# Checked in this order (paperwork first: its titles often also say "comment request").
_NOTICE_MATCH_ORDER = ["paperwork", "privacy", "rfi", "environment", "meetings", "permits"]


def fr_notice_category(title):
    pats = {k: p for k, _, p in NOTICE_CATEGORIES}
    for key in _NOTICE_MATCH_ORDER:
        if re.search(pats[key], title or "", re.I):
            return key
    return NOTICE_OTHER[0]


def _fed_pretty_date(iso):
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", iso or "")
    if not m:
        return ""
    months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep",
              "Oct", "Nov", "Dec"]
    return f"{months[int(m.group(2)) - 1]} {int(m.group(3))}, {m.group(1)}"


def parse_fr_documents(json_text):
    """Pure: Federal Register documents JSON -> hearing records, soonest-closing
    first. The one link is the rule's Regulations.gov comment form when it has one,
    else its Federal Register page (which says how to comment by mail/email)."""
    try:
        docs = (json.loads(json_text) or {}).get("results") or []
    except (json.JSONDecodeError, TypeError, AttributeError):
        return []
    out = []
    for d in docs if isinstance(docs, list) else []:
        num, close = d.get("document_number"), d.get("comments_close_on")
        page = d.get("html_url")
        if not (num and close and page):
            continue
        comment = (d.get("comment_url") or "").replace("http://", "https://", 1)
        # A Regulations.gov comment link names the rule's docket document
        # (e.g. EPA-HQ-OAR-2026-0123-0001); that id is what people search for.
        doc_id = comment.rsplit("/", 1)[-1] if "/commenton/" in comment else num
        agencies = d.get("agency_names") or []
        title = (d.get("title") or "").strip()
        rec = {
            "id": f"us-{num}",
            "jurisdiction": "us",
            "chamber": "federal",
            "committee": agencies[-1] if agencies else "Federal agency",  # most specific
            "title": title,
            "scheduled_iso": close,
            "scheduled_display": "Comments due " + _fed_pretty_date(close),
            "timezone": None,
            "location": "Online · " + ("Regulations.gov" if comment else "Federal Register"),
            "status": "open",
            "bills": [{"id": doc_id, "title": title, "url": page, "slips": None}],
            "details_url": page,
            "witness_slip_url": comment or page,
            "source": "federalregister.gov",
        }
        if d.get("type") == "Notice":
            rec["category"] = fr_notice_category(title)
        out.append(rec)
    out.sort(key=lambda h: (h["scheduled_iso"], h["id"]))
    return out


# The page shows the SHOW_MAX soonest-closing rules and the NOTICE_SHOW soonest-closing
# notices of each kind, each list with a "See all" link to the Federal Register's own list.
SHOW_MAX = 7
NOTICE_SHOW = 2

def fr_full_list_url(today, types=RULE_TYPES):
    """The Federal Register's own search page for documents of `types` whose comment
    period is still open (its HTML search takes the API's conditions, with the date
    as MM/DD/YYYY)."""
    q = [("conditions[comment_date][gte]", f"{today:%m/%d/%Y}")]
    q += [("conditions[type][]", t) for t in types]
    return "https://www.federalregister.gov/documents/search?" + urllib.parse.urlencode(q)


def federal_preview(recs, today):
    """Pure: keep the SHOW_MAX soonest-closing open rules and NOTICE_SHOW notices of each
    kind, and describe the full lists for the page's "See all" links."""
    order = lambda h: (h["scheduled_iso"] or "9999", h["id"])
    rules = sorted((h for h in recs if not h.get("category")), key=order)
    notices = sorted((h for h in recs if h.get("category")), key=order)
    shown = rules[:SHOW_MAX]
    meta = {"open_total": len(rules), "full_list_url": fr_full_list_url(today)}
    if notices:
        cats = []
        for key, label in [(k, l) for k, l, _ in NOTICE_CATEGORIES] + [NOTICE_OTHER]:
            these = [h for h in notices if h["category"] == key]
            if these:
                shown += these[:NOTICE_SHOW]
                cats.append({"key": key, "label": label, "total": len(these)})
        meta.update({"notice_total": len(notices), "notice_categories": cats,
                     "notice_list_url": fr_full_list_url(today, NOTICE_TYPES)})
    return shown, meta


def fetch_fr(url, max_pages=3):
    """All pages of one Federal Register query (the API pages at 1,000)."""
    docs = []
    for _ in range(max_pages):
        text = fetch_text(url) if url else None
        try:
            data = json.loads(text) if text else {}
        except json.JSONDecodeError:
            break
        docs += data.get("results") or []
        url = data.get("next_page_url")
        if not url:
            break
    return docs


def fetch_us(today):
    docs = (fetch_fr(fr_open_for_comment_url(today, RULE_TYPES))
            + fetch_fr(fr_open_for_comment_url(today, NOTICE_TYPES)))
    return parse_fr_documents(json.dumps({"results": docs}))


# --------------------------------------------------------------------------- #
# Iowa public hearings (legis.iowa.gov's own Public Hearings list)
# --------------------------------------------------------------------------- #
# Iowa holds formal public hearings on particular bills, each with its own notice, a sign-up /
# comment form while it's open, the comments people sent, and video. They are listed on the
# Legislature's Public Hearings page (one table, one row per hearing); Iowa's ordinary committee
# meetings come from Open States' scraper as usual, so both show.
IA_HEARINGS = "https://www.legis.iowa.gov/committees/publicHearings"
IA_BASE = "https://www.legis.iowa.gov"


def parse_ia_public_hearings(html_text):
    """The Public Hearings table -> hearing records. Pure."""
    out = []
    # (the page never closes its <tbody>, so read to the end of the table)
    body = re.search(r'<table[^>]*id="sortableTable".*?<tbody>(.*?)</table>', html_text or "", re.S)
    for row in re.findall(r"<tr>(.*?)</tr>", body.group(1) if body else "", re.S):
        cells = re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)
        if len(cells) < 6:
            continue
        m = re.match(r"\s*(\d\d)/(\d\d)/(\d{4})\s+(\d{1,2}):(\d\d)\s*([AP]M)", _plain(cells[0]), re.I)
        mid = re.search(r"meetingID=(\d+)", row)
        if not (m and mid):
            continue
        mo, d, y, hh, mm, ap = m.groups()
        hh = int(hh) % 12 + (12 if ap.upper() == "PM" else 0)
        iso = f"{y}-{mo}-{d}T{hh:02d}:{mm}:00"
        href = lambda cell: next(iter(re.findall(r'href="([^"]+)"', cell)), None)
        absu = lambda u: urllib.parse.urljoin(IA_HEARINGS, html.unescape(u)) if u else None
        bills = []
        for ba in re.findall(r"BillBook\?ga=(\d+)&(?:amp;)?ba=([A-Z]+ ?\d+)", cells[2]):
            bills.append({"id": ba[1].replace(" ", ""), "slips": None,
                          "url": f"{IA_BASE}/legislation/BillBook?ga={ba[0]}&ba={urllib.parse.quote(ba[1])}"})
        subject = _plain(cells[3]) or _plain(cells[2])
        first = bills[0]["id"] if bills else ""
        signup = absu(href(cells[5]))               # only while sign-up is open
        out.append({
            "id": f"ia-hearing-{mid.group(1)}", "jurisdiction": "ia",
            "chamber": "senate" if first.startswith("S") else "house" if first.startswith("H") else "other",
            "committee": "Iowa Legislature public hearing", "title": subject,
            "scheduled_iso": iso, "scheduled_display": iso, "timezone": "America/Chicago",
            "location": (_plain(cells[1]) + " · " if _plain(cells[1]) else "") + "Iowa State Capitol, Des Moines",
            "status": "canceled" if re.search(r"cancel", subject, re.I) else "scheduled",
            "bills": bills,
            "details_url": absu(href(cells[4])) or IA_HEARINGS,   # the hearing's own notice
            "witness_slip_url": signup, "source": "legis.iowa.gov",
        })
    return out


def fetch_ia_hearings():
    return parse_ia_public_hearings(fetch_text(IA_HEARINGS) or "")


# --------------------------------------------------------------------------- #
# New York public hearings (the Legislature's own Public Hearing Calendar)
# --------------------------------------------------------------------------- #
# The Senate and Assembly publish one joint calendar of standing-committee public hearings,
# all year round: committees and chairs, subject, place, time, a contact, and each hearing's
# own notice (which says how to testify or send written testimony). Dates carry no year;
# the calendar's release date ("For Immediate Release … November 25, 2026") supplies it.
NY_HEARINGS = "https://nyassembly.gov/leg/?sh=hear"


def parse_ny_public_hearings(html_text):
    """The Public Hearing Calendar page -> hearing records. Pure."""
    t = html_text or ""
    _MONTH_NUM = {m.lower(): i + 1 for i, m in enumerate(_MONTHS)}
    rel = re.search(r'id="hdr-date">\s*([A-Za-z]+)\s+(\d+),\s*(\d{4})', t)
    if not rel:
        return []
    rel_month, rel_year = _MONTH_NUM.get(rel.group(1)[:3].lower(), 1), int(rel.group(3))
    out = []
    for hid, item in re.findall(r'<ul class="hrg-info-list" id="hrg-(\d+)">(.*?)</ul>', t, re.S):
        d = re.search(r'class="hrg-date">\s*<span>\s*([A-Za-z]+)\.?\s+(\d+)', item)
        tm = re.search(r'time-txt[^>]*>\s*(\d{1,2}):(\d\d)\s*([AP])\.?\s*M', item, re.I)
        if not d:
            continue
        mon = _MONTH_NUM.get(d.group(1)[:3].lower())
        if not mon:
            continue
        year = rel_year + (1 if mon < rel_month - 6 else 0)   # a January hearing on a December calendar
        if tm:
            hh = int(tm.group(1)) % 12 + (12 if tm.group(3).upper() == "P" else 0)
            iso, disp = f"{year}-{mon:02d}-{int(d.group(2)):02d}T{hh:02d}:{tm.group(2)}:00", None
        else:
            iso = f"{year}-{mon:02d}-{int(d.group(2)):02d}T00:00:00"
            disp = f"{_MONTHS[mon - 1]} {int(d.group(2))}, {year} · time not posted"
        comms = [_plain(c) for c in re.findall(r'class="comm-txt">(.*?)</div>', item, re.S)]
        joint = any(c.lower().startswith("joint") for c in comms)
        comms = [re.sub(r"^joint\s*-+\s*", "", c, flags=re.I) for c in comms if c]
        title_m = re.search(r'class="hrg-txt cal-text">(.*?)<div class="hrg-link">', item, re.S)
        notice = re.search(r'<div class="hrg-link"><a[^>]*href="([^"]+)"', item)
        place = re.search(r'class="loca-txt cal-text">(.*?)</div>', item, re.S)
        committee = " · ".join(comms) or "New York State Legislature"
        out.append({
            "id": f"ny-hearing-{hid}", "jurisdiction": "ny",
            "chamber": "joint" if joint or len(comms) > 1 else _os_chamber(committee),
            "committee": committee, "title": _plain(title_m.group(1)) if title_m else "",
            "scheduled_iso": iso, "scheduled_display": disp or iso, "timezone": "America/New_York",
            "location": _plain(place.group(1).replace("<br />", " ")) if place else "",
            "status": "canceled" if re.search(r"cancel|postpone", item, re.I) else "scheduled",
            "bills": [],
            "details_url": urllib.parse.urljoin(NY_HEARINGS, html.unescape(notice.group(1))) if notice else NY_HEARINGS,
            "witness_slip_url": None, "source": "nyassembly.gov",
        })
    return out


def fetch_ny_hearings():
    return parse_ny_public_hearings(fetch_text(NY_HEARINGS) or "")


_BILL_LEAD = re.compile(r"^(?:((?:senate|house) amendments? to)\s+)?((?:[A-Z]\.?\s?){1,6}\d+)\s*(?:\([^)]*\)\s*)?[:–—-]\s*(.+)$", re.I)


def _bill_key(text):
    return re.sub(r"[^A-Z0-9]", "", (text or "").upper())


_PROSE_REF = r"(?:S|H\.\s?R|H\.\s?J\.\s?Res|S\.\s?J\.\s?Res|H\.\s?Res|S\.\s?Res|H\.\s?Con\.\s?Res|S\.\s?Con\.\s?Res)\.\s?\d+"


def _bills_from_prose(h, merged):
    """Descriptions written into a sentence: Congress's "S.462, to provide for …, S.791, to …"
    and Guam's "Resolution No. 238-38 (COR) – “Relative to …”". Each goes beside its bill and
    comes out of the subject. Pure."""
    title = h.get("title") or ""
    # Guam: one resolution presented, its words quoted or after "relative to".
    g = re.search(r"Resolution No\.\s*(\d+)-(\d+)\s*(?:\([^)]*\))?\s*(?:(?:[–—-]|,)\s*[“\"]\s*([^”\"]+?),?\s*[”\"]|,\s*(relative to [^.]+?)(?:\.\s|\.?$))", title)
    if g:
        b = merged.get(_bill_key(f"R{g.group(1)}{g.group(2)}"))
        if b is not None:
            if not b.get("title"):
                b["title"] = (g.group(3) or g.group(4)).strip().rstrip(".;")
                b["title"] = b["title"][:1].upper() + b["title"][1:]
            h["title"] = f"Presentation of Resolution No. {g.group(1)}-{g.group(2)}"
        return
    # Congress: "<ref>, to …" (or "<ref>, and <ref>, bills to …") up to the next bill or the nominations.
    refs = list(re.finditer(rf"({_PROSE_REF})((?:,\s*and\s+{_PROSE_REF})?),\s+((?:bills\s+)?to\s.+?)(?=,\s+(?:and\s+)?{_PROSE_REF},|,\s+and\s+the\s+nominations?\b|,\s+[A-Z][a-z]+(?:\s(?:[A-Z]\.|[A-Z][a-z]+)){{1,3}},\s|\.?$)", title))
    hit = False
    for m in refs:
        desc = m.group(3).strip().rstrip(".")
        for ref in [m.group(1)] + re.findall(_PROSE_REF, m.group(2) or ""):
            b = merged.get(_bill_key(ref))
            if b is not None:
                hit = True
                if not b.get("title"):
                    b["title"] = desc[:1].upper() + desc[1:]
    if hit:
        rest = re.sub(r"\s{2,}", " ", "".join(
            title[a:b] for a, b in zip([0] + [m.end() for m in refs], [m.start() for m in refs] + [len(title)])))
        rest = re.sub(r"(consider)\s*(?:,\s*)+", r"\1 ", rest)
        rest = re.sub(r"(consider)\s*(?:and\s+)?(?=the nomination|$)", r"\1 ", rest)
        rest = re.sub(r"(?:,\s*)+(,|\.|$)", r"\1", rest).strip(" ,.")
        rest = re.sub(r"to consider\s*$", "on the bills below", rest)
        rest = re.sub(r"to consider\s+(?=[A-Z])", "on the bills below and ", rest)
        rest = re.sub(r"to consider\s+the nomination", "on the bills below and the nomination", rest)
        h["title"] = rest


def tidy_bills(h):
    """Each bill once, with its description beside its number, not repeated in the subject.

    Merges repeated bill ids (keeping the first, filling in a missing title or link), then
    moves any "<bill number> – <description>" piece of the subject onto that bill."""
    merged = {}
    for b in h.get("bills") or []:
        k = _bill_key(b.get("id"))
        if k in merged:
            for f in ("title", "url", "govbot_title", "govbot_tags", "slips"):
                if not merged[k].get(f) and b.get(f):
                    merged[k][f] = b[f]
        else:
            merged[k] = b
    h["bills"] = list(merged.values())
    if (h.get("title") or "") and merged:
        _bills_from_prose(h, merged)
    title = h.get("title") or ""
    if not (title and merged):
        return h
    prefix = re.match(r"^(On the agenda:|[A-Z][a-z]+(?: [A-Z][a-z]+)?:)\s*", title)
    head, body = (prefix.group(0), title[prefix.end():]) if prefix and not _BILL_LEAD.match(title) else ("", title)
    keep, last = [], None
    for part in [p.strip() for p in re.split(r";\s+", body) if p.strip()]:
        m = _BILL_LEAD.match(part)
        b = merged.get(_bill_key(m.group(2))) if m else None
        if b:
            desc = m.group(3).strip()
            if m.group(1):
                desc += f" ({m.group(1).split()[0].capitalize()} amendment)"
            b["title"] = desc if not b.get("title") else b["title"]
            last = b if b["title"] == desc else None
        elif last is not None and part[:1].islower():   # "…; rebuttable presumption …" continues that bill
            last["title"] += "; " + part
        else:
            keep.append(part)
            last = None
    rest = "; ".join(keep)
    h["title"] = (head + rest).strip() if rest else ("" if head.strip() == "On the agenda:" or not head else head.rstrip(": "))
    return h


def _us_datetime(date_text, time_text=""):
    """"12/01/2026" + "10:30 AM" (or "9:00 a.m.") -> "2026-12-01T10:30:00"; no time -> midnight."""
    d = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", date_text or "")
    if not d:
        return None
    t = re.search(r"(\d{1,2})(?::(\d\d))?\s*([ap])\.?\s*m", time_text or "", re.I)
    hh, mm = (int(t.group(1)) % 12 + (12 if t.group(3).lower() == "p" else 0), t.group(2) or "00") if t else (0, "00")
    return f"{d.group(3)}-{int(d.group(1)):02d}-{int(d.group(2)):02d}T{hh:02d}:{mm}:00"


# --------------------------------------------------------------------------- #
# District of Columbia: the Council's Hearings Management System (keyless JSON)
# --------------------------------------------------------------------------- #
# lims.dccouncil.gov/hearings is a JavaScript page; it loads each month's hearings from a
# public JSON endpoint (POST {"month","year","committeeId":0,"searchText":""}), the same
# request the page sends. Every hearing has its own page and, for hearings and roundtables,
# its own "Register to testify" form.
DC_CALENDAR_API = "https://lims.dccouncil.gov/Hearings/API/Public/GetHearingsCalendar"
DC_HEARING = "https://lims.dccouncil.gov/Hearings/hearings/{}"
DC_TESTIFY = "https://lims.dccouncil.gov/Hearings/register-to-testify/{}"
DC_TESTIMONY_TYPES = ("hearing", "roundtable", "oversight hearing", "budget oversight hearing")


def parse_dc_hearings(json_text):
    """One or more months of the Council's hearings calendar -> hearing records. Pure."""
    try:
        data = json.loads(json_text or "[]")
    except ValueError:
        return []
    out = []
    for h in data if isinstance(data, list) else []:
        hid, when = h.get("hearingId"), h.get("hearingDateTime") or ""
        if not hid or not re.match(r"\d{4}-\d\d-\d\dT\d\d:\d\d", when):
            continue
        kind = (h.get("hearingType") or "Meeting").strip()
        committee = (h.get("hearingTitle") or "Council of the District of Columbia").strip()
        if h.get("jointHearingCommittees"):
            committee += " (joint with " + h["jointHearingCommittees"].strip() + ")"
        topics, bills = [], []
        for t in h.get("topics") or []:
            topic, num = _plain(t.get("topic") or ""), (t.get("legislationNumber") or "").strip()
            if num:                                   # a bill: its name goes beside its number, not in the subject
                bills.append({"id": num.replace("-", ""), "slips": None, **({"title": topic} if topic else {}),
                              "url": "https://lims.dccouncil.gov/Legislation/" + num})
            elif topic and not re.fullmatch(r"(additional )?meeting|legislative meeting( breakfast)?", topic, re.I):
                topics.append(topic)
        subject = "; ".join(topics[:4]) + (" …" if len(topics) > 4 else "")
        if kind.lower() not in ("meeting", "hearing"):   # say it's a roundtable / oversight hearing
            subject = f"{kind}: {subject}" if subject else kind
        place = ", ".join(x for x in ((h.get("location") or "").replace("Other", "").strip(),
                                      (h.get("locationAddress") or h.get("address") or "").strip()) if x)
        out.append({
            "id": f"dc-{hid}", "jurisdiction": "dc", "chamber": "other",
            "committee": committee, "title": subject,
            "scheduled_iso": when[:16] + ":00", "scheduled_display": when[:16] + ":00", "timezone": "America/New_York",
            "location": place, "status": "canceled" if re.search(r"cancel|postpone", subject + kind, re.I) else "scheduled",
            "bills": bills, "details_url": DC_HEARING.format(hid),
            "witness_slip_url": DC_TESTIFY.format(hid) if kind.lower() in DC_TESTIMONY_TYPES else None,
            "source": "lims.dccouncil.gov",
        })
    return out


def fetch_dc(now, months=3):
    rows = []
    for i in range(months):
        y, m = now.year + (now.month - 1 + i) // 12, (now.month - 1 + i) % 12 + 1
        req = urllib.request.Request(DC_CALENDAR_API, data=json.dumps(
            {"month": m, "year": y, "committeeId": 0, "searchText": ""}).encode(),
            headers={"content-type": "application/json", "user-agent": UA, "accept": "application/json"})
        try:
            with _open(req, FETCH_TIMEOUT) as r:
                rows += json.loads(r.read().decode("utf-8", "replace"))
        except Exception as e:  # noqa: BLE001 - fail-soft
            print(f"warning: DC hearings {y}-{m}: {e}", file=sys.stderr)
        time.sleep(1)
    return parse_dc_hearings(json.dumps(rows))


# --------------------------------------------------------------------------- #
# Michigan: the Legislature's own Committee Meetings list (legislature.mi.gov)
# --------------------------------------------------------------------------- #
# One page lists every upcoming House and Senate committee meeting; each meeting has its own
# page with the room, time and agenda (the bills, each with its one-line description). Plain
# HTML, no key. (house.mi.gov, which Open States' scraper reads, answers 403; this site doesn't.)
MI_MEETINGS = "https://www.legislature.mi.gov/Committees/Meetings"
MI_MEETING = "https://www.legislature.mi.gov/Committees/Meeting?meetingID={}"


def parse_mi_meeting_list(html_text):
    """The Committee Meetings page -> [(meetingID, chamber)]. Pure."""
    t, out = html_text or "", []
    for chamber in ("senate", "house"):
        sec = re.search(rf"<h2>\s*{chamber} Committee Meetings\s*</h2>(.*?)</ul>", t, re.S | re.I)
        for mid in re.findall(r'href="/Committees/Meeting\?meetingID=(\d+)"', sec.group(1) if sec else ""):
            if mid not in [m for m, _ in out]:
                out.append((mid, chamber))
    return out


def parse_mi_meeting(html_text, mid, chamber):
    """One meeting page -> a hearing record (None if it isn't one). Pure."""
    f = {k.strip().lower(): v for k, v in re.findall(
        r'<div class="formLeft">([^<]+)</div>\s*<div class="formRight">(.*?)</div>\s*</div>', html_text or "", re.S)}
    iso = _us_datetime(_plain(f.get("date", "")), _plain(f.get("time", "")))
    if not iso:
        return None
    agenda = f.get("agenda", "")
    bills, topics = [], []
    for part in re.split(r"(?:<br\s*/?>\s*){2,}", agenda):
        b = re.search(r'docTypes=(House|Senate) (Bill|Joint Resolution|Resolution|Concurrent Resolution)&(?:amp;)?sessions=([\d-]+)&(?:amp;)?number=(\d+)">([^<]+)</a>', part)
        text = _plain(part)
        if b:
            code = {"Bill": "B", "Joint Resolution": "JR", "Resolution": "R", "Concurrent Resolution": "CR"}[b.group(2)]
            bid = b.group(1)[0] + code + b.group(4)
            text = re.sub(r"^[A-Z]+ \d+\s*(\([^)]*\))?\s*", "", text).rstrip(" .")
            bills.append({"id": bid, "slips": None, **({"title": text} if text else {}),   # its description, beside its number
                          "url": "https://www.legislature.mi.gov/Bills/Bill?ObjectName="
                          + f"{b.group(3).split('-')[0]}-{b.group(1)[0]}{code}-{int(b.group(4)):04d}"})
        elif text and not re.match(r"and any other business|^time notes?$", text, re.I):
            topics.append(text)
    topics = [t.rstrip(". ") for t in topics]
    topics = [t[:89].rsplit(" ", 1)[0].rstrip(";,") + "…" if len(t) > 90 else t for t in topics]
    note = _plain(f.get("time notes", ""))
    committee = _plain(f.get("committee(s)", "")) or "Michigan Legislature committee"
    return {
        "id": f"mi-{mid}", "jurisdiction": "mi", "chamber": chamber,
        "committee": committee, "title": "; ".join(topics[:3]) + (" …" if len(topics) > 3 else ""),
        "scheduled_iso": iso, "scheduled_display": iso, "timezone": "America/Detroit",
        "location": _plain(f.get("location", "")) + (f" · {note}" if note else ""),
        "status": "canceled" if re.search(r"cancel|postpone", note + committee, re.I) else "scheduled",
        "bills": bills, "details_url": MI_MEETING.format(mid), "witness_slip_url": None,
        "source": "legislature.mi.gov",
    }


def fetch_mi():
    out = []
    for mid, chamber in parse_mi_meeting_list(fetch_text(MI_MEETINGS) or "")[:150]:
        rec = parse_mi_meeting(fetch_text(MI_MEETING.format(mid)) or "", mid, chamber)
        if rec:
            out.append(rec)
        time.sleep(0.5)
    return out


# --------------------------------------------------------------------------- #
# Vermont: the General Assembly's own committee agendas (keyless JSON)
# --------------------------------------------------------------------------- #
# legislature.vermont.gov lists every committee on its Scheduled Committee Meetings page; each
# committee's "Previous Meetings" table loads from a keyless JSON endpoint (the page's own request)
# that also holds the agendas already posted for coming days: one row per agenda item (time, subject,
# bill, witness). A meeting is one MeetingID (a committee's day). Sessions are bienniums named by
# their even year (2027-2028 = 2028). Open States' Vermont scraper stopped at the 2027-28 session.
VT_SITE = "https://legislature.vermont.gov"
VT_MEETINGS = VT_SITE + "/committee/meetings/{}"
VT_HISTORY_PAGE = VT_SITE + "/committee/meeting-history/{}/{}"
VT_HISTORY = VT_SITE + "/committee/loadHistoryByCommittee/{}/?committee={}&sessionId={}"
VT_MEETING = VT_SITE + "/committee/meeting-detail/{}/{}/{}"
VT_BILL = VT_SITE + "/bill/status/{}/{}"
# Agenda items that aren't the committee's business: the floor, meals, breaks, caucuses.
_VT_ROUTINE = re.compile(r"^(adjourn|break|lunch|house floor|senate floor|joint assembly|caucus|caucuses|"
                         r"lunch and caucuses|caucuses and lunch|no committee meeting scheduled|security briefing|"
                         r"committee discussion)\b", re.I)


def parse_vt_committees(html_text, bien):
    """The Scheduled Committee Meetings page -> [(committee page id, name)]. Pure."""
    found = re.findall(rf'href="/committee/detail/{re.escape(str(bien))}/(\d+)">\s*([^<]+?)\s*</a>', html_text or "")
    return list(dict.fromkeys((i, html.unescape(n)) for i, n in found))


def parse_vt_history_page(html_text):
    """A committee's Previous Meetings page -> (its full name, its room, the sessionId its data uses). Pure."""
    h1 = re.search(r"<h1>\s*([^<]+?)\s*<span", html_text or "")
    room = re.search(r'primary-text-light"[^>]*>([^<]+)</span>', html_text or "")
    sid = re.search(r"loadHistoryByCommittee/\d+/\?committee=\d+\\x26sessionId=(\d+)", html_text or "")
    return (html.unescape(h1.group(1)) if h1 else "", html.unescape(room.group(1).strip()) if room else "",
            sid.group(1) if sid else "")


def _vt_time(slot):
    t = re.match(r"(\d{1,2}):(\d\d)\s*([AP])M", slot or "", re.I)
    return (int(t.group(1)) % 12 + (12 if t.group(3).upper() == "P" else 0), int(t.group(2))) if t else None


def parse_vt_history(json_text, bien, page_id, committee, room, today):
    """A committee's meetings JSON -> hearing records for meetings on or after today ("YYYY-MM-DD"). Pure."""
    try:
        days = json.loads(json_text or "{}").get("data") or []
    except (json.JSONDecodeError, AttributeError):
        return []
    meetings = {}
    for day in days:
        for e in day.get("Events") or []:
            if (e.get("SortDate") or "") >= today and e.get("MeetingID"):
                meetings.setdefault(e["MeetingID"], []).append(e)
    chamber = "lower" if committee.startswith("House") else "upper" if committee.startswith("Senate") else "joint"
    out = []
    for mid, items in meetings.items():
        items.sort(key=lambda e: int(e.get("AgendaSupportSeqNbr") or 0))
        work = [e for e in items if e.get("BillNumber") or (e.get("Subject") and not _VT_ROUTINE.match(e["Subject"].strip()))]
        if not work:
            continue                                     # only the floor, meals and breaks that day
        times = [t for t in (_vt_time(e.get("TimeSlot")) for e in work) if t]
        hh, mm = min(times) if times else (0, 0)
        date = items[0]["SortDate"]
        subjects = list(dict.fromkeys(_plain(e["Subject"]) for e in work if e.get("Subject") and not e.get("BillNumber")))
        bills = {}
        for e in work:
            num = (e.get("BillNumber") or "").strip()
            if num and num not in bills:
                bills[num] = {"id": num.replace(".", "").replace(" ", ""), "slips": None,
                              **({"title": _plain(e["BillTitle"])} if e.get("BillTitle") else {}),
                              "url": VT_BILL.format(bien, num)}
        public = any("public hearing" in (e.get("HearingType") or "").lower() for e in items)
        title = "; ".join(s[:110] for s in subjects[:4]) + (" …" if len(subjects) > 4 else "")
        out.append({
            "id": f"vt-{bien}-{page_id}-{mid}", "jurisdiction": "vt", "chamber": chamber,
            "committee": committee, "title": ("Public hearing: " if public else "") + title if title or public else "",
            "scheduled_iso": f"{date}T{hh:02d}:{mm:02d}:00", "scheduled_display": f"{date}T{hh:02d}:{mm:02d}:00",
            "timezone": "America/New_York", "location": room,
            "status": "scheduled", "bills": list(bills.values()),
            "details_url": VT_MEETING.format(bien, page_id, mid), "witness_slip_url": None,
            "source": "legislature.vermont.gov",
        })
    return out


def fetch_vt(now=None):
    now = now or datetime.now(timezone.utc)
    today = now.strftime("%Y-%m-%d")
    biens = [now.year + (now.year % 2)]
    if now.month == 12 and now.year % 2 == 0:
        biens.append(now.year + 2)                   # December before a new biennium: its first agendas
    out = []
    for bien in biens:
        committees = parse_vt_committees(fetch_text(VT_MEETINGS.format(bien)) or "", bien)
        if not committees:
            continue
        name, room, sid = parse_vt_history_page(fetch_text(VT_HISTORY_PAGE.format(bien, committees[0][0])) or "")
        if not sid:
            continue
        rooms = {committees[0][0]: (name, room)}
        for page_id, short in committees:
            got = fetch_text(VT_HISTORY.format(bien, page_id, sid)) or ""
            time.sleep(0.3)
            if not parse_vt_history(got, bien, page_id, short, "", today):
                continue
            if page_id not in rooms:                     # its full name and room, only once it has meetings ahead
                n, r, _ = parse_vt_history_page(fetch_text(VT_HISTORY_PAGE.format(bien, page_id)) or "")
                rooms[page_id] = (n, r)
            full, r = rooms[page_id]
            out.extend(parse_vt_history(got, bien, page_id, full or short, r, today))
    return out


# --------------------------------------------------------------------------- #
# Northern Mariana Islands: the Commonwealth Legislature's own "Upcoming Events"
# --------------------------------------------------------------------------- #
# cnmileg.net's home page lists upcoming events; each opens a small event page with the time,
# place and its "Notice & Agenda" PDF. Plain HTML. (Open States' scraper for it uses a
# bot-protection bypass, so it isn't run; this needs none.)
MP_HOME = "https://www.cnmileg.net/"
MP_EVENT = "https://www.cnmileg.net/calendar_event.asp?calID={}"


def parse_mp_upcoming(html_text):
    """The home page's Upcoming Events -> [calID]. Pure."""
    box = re.search(r'<div id="calhome">(.*?)</div>', html_text or "", re.S)
    return list(dict.fromkeys(re.findall(r"calendar_event\.asp\?calID=(\d+)", box.group(1) if box else "")))


def parse_mp_event(html_text, cal_id):
    """One event page -> a hearing record, only for committee meetings and hearings. Pure."""
    t = _plain(html_text or "")
    m = re.search(r"(\d{1,2}/\d{1,2}/\d{4})\s+(.+?)\s+Time:\s*(.*?)\s+Location:\s*(.*?)\s+(?:Notice|Last updated|Close this)", t)
    if not m:
        return None
    date, title, tm, place = m.groups()
    if not re.search(r"committee|hearing|meeting|oversight", title, re.I):
        return None                                   # floor sessions and Youth Congress days aren't hearings
    notice = re.search(r'href="([^"]+\.pdf)"[^>]*>\s*Notice', html_text or "", re.I)
    iso = _us_datetime(date, tm)
    committee = re.sub(r"\s+(committee meeting|meeting|public hearing)$", "", title, flags=re.I).strip()
    return {
        "id": f"mp-{cal_id}", "jurisdiction": "mp", "chamber": _os_chamber(title),
        "committee": committee or title, "title": "Public hearing" if re.search(r"public hearing", title, re.I) else "",
        "scheduled_iso": iso, "scheduled_display": iso, "timezone": "Pacific/Saipan",
        "location": place.rstrip("."), "status": "canceled" if re.search(r"cancel|postpone", title, re.I) else "scheduled",
        "bills": [],
        "details_url": urllib.parse.urljoin(MP_HOME, html.unescape(notice.group(1))) if notice else MP_EVENT.format(cal_id),
        "witness_slip_url": None, "source": "cnmileg.net",
    }


def fetch_mp():
    out = []
    for cid in parse_mp_upcoming(fetch_text(MP_HOME) or "")[:40]:
        rec = parse_mp_event(fetch_text(MP_EVENT.format(cid)) or "", cid)
        if rec:
            out.append(rec)
        time.sleep(1)
    return out


# --------------------------------------------------------------------------- #
# North Carolina: the General Assembly's own Legislative Calendar
# --------------------------------------------------------------------------- #
# ncleg.gov/LegislativeCalendar lists every committee, commission and floor meeting; a
# committee or commission meeting links its own event page (/LegislativeCalendarEvent/<id>).
# Floor sessions link the chamber dashboard instead and are skipped.
NC_CALENDAR = "https://www.ncleg.gov/LegislativeCalendar"
NC_EVENT = "https://www.ncleg.gov/LegislativeCalendarEvent/{}"


def parse_nc_calendar(html_text):
    """The Legislative Calendar page -> hearing records. Pure."""
    out = []
    for day in re.split(r'<div class="row cal-event-day">', html_text or "")[1:]:
        dm = re.search(r'cal-event-day-full">\s*[A-Za-z]+,\s+([A-Za-z]+)\s+(\d{1,2}),\s+(\d{4})', day)
        if not dm:
            continue
        mon = [m.lower() for m in _MONTHS].index(dm.group(1)[:3].lower()) + 1 if dm.group(1)[:3].lower() in [m.lower() for m in _MONTHS] else 0
        if not mon:
            continue
        for ev in re.split(r'<div class="cal-event row">', day)[1:]:
            link = re.search(r'href="/LegislativeCalendarEvent/(\d+)[^"]*"[^>]*title="Event details">([^<]*)</a>', ev)
            if not link:
                continue
            cols = re.findall(r'<div class="col-12(?! cal-event-day-full)[^"]*">(.*?)</div>', ev, re.S)
            tm = _plain(cols[0]) if cols else ""
            who = re.search(r'<span class="text-dark fw-bold">([^<]*)</span>(.*?)$', cols[1] if len(cols) > 1 else "", re.S)
            name = _plain(who.group(2)) if who else ""
            house = (who.group(1) if who else "").strip(" :").lower()
            if not name or re.search(r"\bsession\b|convenes|adjourn", name, re.I):
                continue                              # floor sessions aren't hearings
            iso = _us_datetime(f"{mon}/{dm.group(2)}/{dm.group(3)}", tm)
            out.append({
                "id": f"nc-cal-{link.group(1)}", "jurisdiction": "nc",
                "chamber": house if house in ("house", "senate") else _os_chamber(name),
                "committee": name, "title": "",
                "scheduled_iso": iso, "scheduled_display": iso, "timezone": "America/New_York",
                "location": _plain(link.group(2)),
                "status": "canceled" if re.search(r"cancel|postpone", ev, re.I) else "scheduled",
                "bills": [], "details_url": NC_EVENT.format(link.group(1)), "witness_slip_url": None,
                "source": "ncleg.gov",
            })
    return out


def fetch_nc():
    return parse_nc_calendar(fetch_text(NC_CALENDAR) or "")


# --------------------------------------------------------------------------- #
# Ohio: the Legislature's own data service (search-prod.lis.state.oh.us, keyless)
# --------------------------------------------------------------------------- #
# The Ohio House and Senate sites are built on this service: "pending" committee meetings per
# chamber (date, time, room, canceled flag and the agenda's bills and appointees), the
# committee list, and every bill's short title. Each meeting has its own page on its chamber's
# site (/committees/<committee>/meetings/<meeting id>).
OH_API = "https://search-prod.lis.state.oh.us/api/v2/general_assembly_136/"
OH_SITE = {"house": "https://www.ohiohouse.gov", "senate": "https://www.ohiosenate.gov"}
_OH_BILL = re.compile(r"(?:(?:Am\.|Sub\.)\s*)*([HS])\.\s*(B|J\.\s*R|C\.\s*R|R)\.\s*No\.\s*(\d+)")


def _oh_slug(name):
    return re.sub(r"[^a-z0-9]+", "-", (name or "").lower().replace("&", "and")).strip("-")


def parse_oh_meetings(meetings_json, committees_json, bill_titles=None, today=""):
    """Ohio's pending committee meetings -> hearing records. bill_titles: {"hb1018": short title}. Pure."""
    try:
        meetings = json.loads(meetings_json or "[]")
        committees = {c["lpid"]: c for c in json.loads(committees_json or "[]")}
    except (ValueError, KeyError, TypeError):
        return []
    titles, out = bill_titles or {}, []
    for m in meetings if isinstance(meetings, list) else []:
        date, tm, mid = m.get("meeting_date") or "", m.get("meeting_time") or "", m.get("meeting_id") or ""
        if not (re.fullmatch(r"\d{4}-\d\d-\d\d", date) and mid) or date < today:
            continue
        c = committees.get(m.get("committee_lpid"), {})
        chamber = (c.get("chamber") or ("House" if "_h_" in mid else "Senate")).lower()
        name = c.get("name") or "Ohio General Assembly committee"
        bills, people = [], []
        for item in [x.strip() for x in re.split(r",\s*(?=(?:Am\.|Sub\.|[HS]\.\s*[BJCR]|[A-Z][a-zA-Z.'-]+\s))", m.get("agenda_summary") or "") if x.strip()]:
            b = _OH_BILL.search(item)
            if b:
                bid = b.group(1) + re.sub(r"[^A-Z]", "", b.group(2)) + b.group(3)
                num = bid.lower()
                if bid not in [x["id"] for x in bills]:
                    bills.append({"id": bid, "slips": None, **({"title": titles[num]} if titles.get(num) else {}),
                                  "url": f"{OH_SITE['house' if bid[0] == 'H' else 'senate']}/legislation/136/{num}"})
            elif " - " in item:                       # "William Alloway - Reclamation Commission": an appointee
                people.append(item)
        subject = (f"Confirmation hearings for {len(people)} appointee{'s' if len(people) > 1 else ''} to state boards"
                   if people else "")
        hh = re.match(r"(\d{1,2}):(\d\d)", tm)
        iso = f"{date}T{int(hh.group(1)):02d}:{hh.group(2)}:00" if hh else f"{date}T00:00:00"
        out.append({
            "id": f"oh-{mid}", "jurisdiction": "oh", "chamber": chamber if chamber in ("house", "senate") else "joint",
            "committee": name, "title": subject,
            "scheduled_iso": iso, "scheduled_display": iso, "timezone": "America/New_York",
            "location": ", ".join(x for x in ((m.get("location") or "").strip(), "Ohio Statehouse, Columbus") if x)
                        + (" · after session" if m.get("after_session") else ""),
            "status": "canceled" if m.get("canceled") else "scheduled",
            "bills": bills,
            "details_url": f"{OH_SITE.get(chamber, OH_SITE['house'])}/committees/{_oh_slug(name)}/meetings/{mid}",
            "witness_slip_url": None, "source": "legislature.ohio.gov",
        })
    return out


def parse_oh_bill_titles(json_text):
    """Ohio's bill list -> {"hb1018": short title}. Pure."""
    try:
        rows = json.loads(json_text or "[]")
    except ValueError:
        return {}
    out = {}
    for r in rows if isinstance(rows, list) else []:
        num, t = (r.get("number") or "").lower(), (r.get("short_title") or "").strip()
        if num and t and num not in out:
            out[num] = t
    return out


def fetch_oh(now):
    day = now.strftime("%Y-%m-%d")
    comm = fetch_text(OH_API + "committees/") or "[]"
    meetings = []
    for ch in ("house", "senate"):
        try:
            meetings += json.loads(fetch_text(f"{OH_API}committees/meetings/{ch}/{day}") or "[]")
        except ValueError:
            pass
    if not meetings:
        return []
    titles = parse_oh_bill_titles(fetch_text(OH_API + "legislation/", timeout=120) or "[]")
    return parse_oh_meetings(json.dumps(meetings), comm, titles, day)


# --------------------------------------------------------------------------- #
# Puerto Rico Senate: its own legislative calendar (senado.pr.gov)
# --------------------------------------------------------------------------- #
# The Senate's home page lists its upcoming public hearings ("Vista Pública") and other
# committee activities; each opens its own page with the committee, room and a description
# of the measure. Published in Spanish; shown as published. Measure numbers use Puerto
# Rico's own abbreviations (P. del S. 1525 -> PS1525, R. del S. 429 -> RS429, R. C. de la C. -> RCC).
PR_SENADO = "https://senado.pr.gov/"
PR_EVENT = "https://senado.pr.gov/calendariolegislativo?id={}"
_PR_MONTHS = {m: i + 1 for i, m in enumerate(["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
                                              "agosto", "septiembre", "octubre", "noviembre", "diciembre"])}
_PR_MEASURE = re.compile(r"(Proyecto|Resolución Conjunta|Resolución Concurrente|Resolución)\s+(?:de la|del)\s+(Senado|Cámara)\s+(\d+)")


def _pr_bill_id(kind, body, num):
    k = {"Proyecto": "P", "Resolución": "R", "Resolución Conjunta": "RC", "Resolución Concurrente": "RConc"}[kind]
    return f"{k}{'S' if body == 'Senado' else 'C'}{num}"


def parse_pr_upcoming(html_text):
    """The Senate home page's Calendario Legislativo -> [event id]. Pure."""
    box = re.search(r'class="module calendario_legislativo "(.*?)</div></div></div>', html_text or "", re.S)
    return list(dict.fromkeys(re.findall(r"calendariolegislativo\?id=(\d+)", box.group(1) if box else html_text or "")))


def parse_pr_event(html_text, eid):
    """One Senate calendar event page -> a hearing record (None for floor sessions). Pure."""
    t = html_text or ""
    field = lambda name: _plain((re.search(rf'<div class="c-tit">{name}</div>\s*<div class="c-body">(.*?)</div>', t, re.S) or [None, ""])[1])
    fecha = re.search(r'<div class="fecha">\s*\w+,\s*(\d{1,2}) de (\w+) de (\d{4})', t)
    hora = _plain((re.search(r'<div class="hora">(.*?)</div>', t, re.S) or [None, ""])[1])
    name = re.search(r'<div class="sesionName">(.*?)</div>', t, re.S)
    if not (fecha and name):
        return None
    kind, committee = field("Categoría"), field("Comisión")
    if not committee and not re.search(r"vista|inspecci|reuni|audiencia", kind, re.I):
        return None                                   # floor sessions aren't hearings
    mon = _PR_MONTHS.get(fecha.group(2).lower())
    if not mon:
        return None
    hm = re.match(r"(\d{1,2}):(\d\d)\s*([AP])M", hora, re.I)
    hh = (int(hm.group(1)) % 12 + (12 if hm.group(3).upper() == "P" else 0)) if hm else 0
    iso = f"{fecha.group(3)}-{mon:02d}-{int(fecha.group(1)):02d}T{hh:02d}:{hm.group(2) if hm else '00'}:00"
    desc = field("Descripción")
    bills = []
    for mm in _PR_MEASURE.finditer(desc + " " + _plain(name.group(1))):
        bid = _pr_bill_id(*mm.groups())
        if bid not in [b["id"] for b in bills]:
            q = re.search(rf"{re.escape(mm.group(0))}\s*,?\s*[“\"]\s*(.+?)\s*[”\"]", desc)
            d = q.group(1).rstrip(".") if q else ""
            d = d[:219].rsplit(" ", 1)[0].rstrip(",;") + "…" if len(d) > 220 else d
            bills.append({"id": bid, "slips": None, "url": None, **({"title": d} if d else {})})
    english = {"vista pública": "Public hearing", "inspección ocular": "Site inspection", "reunión ejecutiva": "Executive meeting"}
    subject = f"{english[kind.lower()]} ({kind})" if kind.lower() in english else kind
    if desc and not bills:
        subject = f"{subject}: {desc}" if subject else desc
    return {
        "id": f"pr-senado-{eid}", "jurisdiction": "pr", "chamber": "senate",
        "committee": committee or "Senado de Puerto Rico", "title": subject,
        "scheduled_iso": iso, "scheduled_display": iso, "timezone": "America/Puerto_Rico",
        "location": ", ".join(x for x in (field("Lugar"), "El Capitolio, San Juan") if x),
        "status": "canceled" if re.search(r"cancela|pospuest", desc + kind, re.I) else "scheduled",
        "bills": bills, "details_url": PR_EVENT.format(eid), "witness_slip_url": None, "source": "senado.pr.gov",
    }


def fetch_pr():
    out = []
    for eid in parse_pr_upcoming(fetch_text(PR_SENADO) or "")[:40]:
        rec = parse_pr_event(fetch_text(PR_EVENT.format(eid)) or "", eid)
        if rec:
            out.append(rec)
        time.sleep(1)
    return out


# --------------------------------------------------------------------------- #
# Local governments on Legistar (Cook County, Cleveland, …): their own meeting system's public data
# --------------------------------------------------------------------------- #
# Many cities and counties run their meetings and legislation on Legistar, and its keyless public
# data service (webapi.legistar.com/v1/<client>/…) is what their own Legistar site shows: every
# meeting (body, date, time, room, its own MeetingDetail page) and each meeting's agenda items, with
# each piece of legislation's file number, title and own page. One reader serves them all; a place is
# one line in LEGISTAR (code, client, name, time zone, the building a bare room name is in).
LEGISTAR_API = "https://webapi.legistar.com/v1/{}/"
LEGISTAR = {
    "cook": ("cook-county", "Cook County Board", "America/Chicago", ""),
    "cle": ("cityofcleveland", "Cleveland City Council", "America/New_York", "Cleveland City Hall, 601 Lakeside Ave E"),
    "cpd": ("chicagoparkdistrict", "Chicago Park District Board", "America/Chicago", ""),
    "sea": ("seattle", "Seattle City Council", "America/Los_Angeles", ""),   # its rooms name the building
    "bos": ("boston", "Boston City Council", "America/New_York", "Boston City Hall, 1 City Hall Square",
            {"skip": r"school committee|zoning|planning|bpda|redevelopment|licensing|landmarks|commission"}),
    "den": ("denver", "Denver City Council", "America/Denver", ""),
    "atx": ("austintexas", "Austin City Council", "America/Chicago", "Austin City Hall, 301 W. 2nd Street"),
    "mke": ("milwaukee", "Milwaukee Common Council", "America/Chicago", "Milwaukee City Hall, 200 E. Wells Street",
            {"only": r"^(common council|community & economic development committee|finance & personnel committee|"
                     r"judiciary & legislation committee|licenses committee|public safety and health committee|"
                     r"public works committee|steering & rules committee|zoning, neighborhoods & development committee)$"}),
    "phx": ("phoenix", "Phoenix City Council", "America/Phoenix", "Phoenix City Council Chambers, 200 W. Jefferson Street",
            {"skip": r"information packet"}),
    "dal": ("cityofdallas", "Dallas City Council", "America/Chicago", "Dallas City Hall, 1500 Marilla Street",
            {"skip": r"commission|board|corporation|panel|fund|zone|center"}),
    "sjc": ("sanjose", "San José City Council", "America/Los_Angeles", "San José City Hall, 200 E. Santa Clara Street",
            {"skip": r"commission|board|authority|hearing|advisory|miscellaneous|closed session|measure t|youth"}),
    "oak": ("oakland", "Oakland City Council", "America/Los_Angeles", "Oakland City Hall, 1 Frank H. Ogawa Plaza",
            {"skip": r"office of the mayor"}),
    "nash": ("nashville", "Nashville Metropolitan Council", "America/Chicago", "Historic Metro Courthouse, 1 Public Square",
             {"only": r"^(metropolitan council|.*committee)$"}),
    "sac": ("sacramento", "Sacramento City Council", "America/Los_Angeles", "Sacramento City Hall, 915 I Street",
            {"skip": r"commission|board|authority|plan|fund|trust|closed session|litigation|workers"}),
    "kc": ("kansascity", "Kansas City Council", "America/Chicago", "Kansas City City Hall, 414 E. 12th Street",
           {"only": r"^(council|business session|finance, governance and public safety committee|"
                    r"neighborhood planning and development committee|transportation, infrastructure and operations committee|"
                    r"joint committee of the council standing committees)$"}),
}
# A fifth item, where given, says which of a client's bodies are the council and its committees: "only" those
# matching, or all but those matching "skip" (city calendars also hold boards and commissions).


def legistar_wanted(code, body):
    opt = LEGISTAR[code][4] if len(LEGISTAR[code]) > 4 else {}
    b = (body or "").strip()
    if opt.get("only") and not re.search(opt["only"], b, re.I):
        return False
    return not (opt.get("skip") and re.search(opt["skip"], b, re.I))
LEGISTAR_DAYS = 45            # meetings this far ahead
LEGISTAR_MAX = 60             # meetings read per place per refresh (each costs one agenda request)
# Comment sentences that only say how to watch, or when the notice went out.
_LG_NOISE = re.compile(r"live broadcast|youtube|livestream|channel \d+|tv ?20|see meeting notice|issued on|"
                       r"tentative agenda|^www\.|https?://", re.I)


def legistar_subject(comment):
    """A meeting's comment, minus the sentences about broadcasts and notices. Pure."""
    parts = re.split(r"(?<=[.!?])\s+|\s+\*\s+|\s+-\s+(?=[A-Z])", _plain(comment or ""))
    return " ".join(p for p in parts if p and not _LG_NOISE.search(p)).strip()


def parse_legistar_items(items_json, client):
    """One meeting's agenda items -> its bills (legislation with a file number), in agenda order. Pure."""
    try:
        items = json.loads(items_json or "[]")
    except ValueError:
        return []
    bills = []
    for it in sorted(items if isinstance(items, list) else [], key=lambda x: x.get("EventItemAgendaSequence") or 0):
        f = (it.get("EventItemMatterFile") or "").strip()
        # "Item" filings are the meeting's own notices and papers, not legislation.
        if not f or f in [b["id"] for b in bills] or (it.get("EventItemMatterType") or "").lower() in ("item", "notice"):
            continue
        title = _plain(it.get("EventItemTitle") or it.get("EventItemMatterName") or "")
        title = title[:219].rsplit(" ", 1)[0].rstrip(",;") + "…" if len(title) > 220 else title
        url = (f"https://{client}.legistar.com/LegislationDetail.aspx?ID={it['EventItemMatterId']}&GUID={it['EventItemMatterGuid']}"
               if it.get("EventItemMatterId") and it.get("EventItemMatterGuid") else None)
        bills.append({"id": f, "slips": None, "url": url, **({"title": title} if title else {})})
    return bills[:40]


def parse_legistar_events(events_json, code, items_by_event=None):
    """A place's Legistar meetings -> hearing records. items_by_event: {EventId: items JSON}. Pure."""
    client, name, tz, building = LEGISTAR[code][:4]
    try:
        events = json.loads(events_json or "[]")
    except ValueError:
        return []
    out = []
    for e in events if isinstance(events, list) else []:
        day = (e.get("EventDate") or "")[:10]
        if not re.fullmatch(r"\d{4}-\d\d-\d\d", day) or not e.get("EventId"):
            continue
        if not legistar_wanted(code, e.get("EventBodyName")):
            continue
        t = re.match(r"(\d{1,2}):(\d\d)\s*([AP])M", e.get("EventTime") or "", re.I)
        hh = (int(t.group(1)) % 12 + (12 if t.group(3).upper() == "P" else 0)) if t else 0
        iso = f"{day}T{hh:02d}:{t.group(2) if t else '00'}:00"
        comment = e.get("EventComment") or ""
        status = (e.get("EventAgendaStatusName") or "") + " " + comment + " " + (e.get("EventBodyName") or "")
        out.append({
            "id": f"{code}-lg-{e['EventId']}", "jurisdiction": code, "chamber": "other",
            "committee": _plain(e.get("EventBodyName") or name), "title": legistar_subject(comment),
            "scheduled_iso": iso, "scheduled_display": iso, "timezone": tz,
            "location": ", ".join(x for x in (_plain(e.get("EventLocation") or "").rstrip("."), building)
                                  if x and not (x == building and building.split(",")[0] in (e.get("EventLocation") or ""))),
            "status": "canceled" if re.search(r"\bcancel|\bnot meeting\b", status, re.I) else "scheduled",
            "bills": parse_legistar_items((items_by_event or {}).get(e["EventId"]), client),
            "details_url": e.get("EventInSiteURL") or None, "witness_slip_url": None,
            "source": f"{client}.legistar.com",
        })
    return out


def fetch_legistar(code, now):
    client = LEGISTAR[code][0]
    api = LEGISTAR_API.format(client)
    start, end = now.strftime("%Y-%m-%d"), (now + timedelta(days=LEGISTAR_DAYS)).strftime("%Y-%m-%d")
    events_json = fetch_text(f"{api}events?$filter=EventDate+ge+datetime'{start}'+and+EventDate+lt+datetime'{end}'"
                             "&$orderby=EventDate") or "[]"
    try:
        ids = [e["EventId"] for e in json.loads(events_json) if legistar_wanted(code, e.get("EventBodyName"))][:LEGISTAR_MAX]
    except (ValueError, KeyError, TypeError):
        return []
    items = {}
    for eid in ids:
        items[eid] = fetch_text(f"{api}events/{eid}/eventitems?AgendaNote=1&MinutesNote=0&Attachments=0") or "[]"
        time.sleep(0.3)
    return parse_legistar_events(events_json, code, items)


# --------------------------------------------------------------------------- #
# Chicago Board of Education (CPS): its own meetings and committees pages (cpsboe.org)
# --------------------------------------------------------------------------- #
# cpsboe.org lists upcoming Board meetings (/meetings) and committee meetings (/committees); each has
# its own page with the full date and time, the place, and when speaker sign-up opens and closes
# (a lottery then picks the speakers). Plain HTML.
CPS_BASE = "https://www.cpsboe.org"
CPS_LISTS = ("/meetings", "/committees")
_MONTH_FULL = ["january", "february", "march", "april", "may", "june", "july", "august", "september",
               "october", "november", "december"]


def parse_cps_list(html_text):
    """An upcoming-meetings list -> [meeting page path]. Pure."""
    box = re.search(r'<dl class="calendar">(.*?)</dl>', html_text or "", re.S)
    return list(dict.fromkeys(re.findall(r'href="(/(?:meetings|committees)/details/\d+)"', box.group(1) if box else "")))


def parse_cps_meeting(html_text, path):
    """One meeting page -> a hearing record. Pure."""
    t = html_text or ""
    name = re.search(r"<h1>(.*?)</h1>", t, re.S)
    when = re.search(r'<h2 class="datetime">\s*\w+,\s+(\w+)\s+(\d{1,2}),\s+(\d{4})(?:\s+at\s+(\d{1,2}):(\d\d)\s*([AP])M)?', t, re.I)
    if not (name and when) or when.group(1).lower() not in _MONTH_FULL:
        return None
    mon = _MONTH_FULL.index(when.group(1).lower()) + 1
    hh = (int(when.group(4)) % 12 + (12 if when.group(6).upper() == "P" else 0)) if when.group(4) else 0
    iso = f"{when.group(3)}-{mon:02d}-{int(when.group(2)):02d}T{hh:02d}:{when.group(5) or '00'}:00"
    place = re.search(r'</h2>\s*<p>(.*?)<a ', t, re.S)
    location = ", ".join(x.strip() for x in re.split(r"<br\s*/?>", place.group(1)) if x.strip()) if place else ""
    reg = re.search(r"registration to speak will be available beginning (\w+), (\w+ \d{1,2})\w*,? at ([\d:]+ [ap]\.m\.) "
                    r"and will close on (\w+), (\w+ \d{1,2})\w*,? at ([\d:]+ [ap]\.m\.)", _plain(t), re.I)
    subject = (f"Sign up to speak from {reg.group(1)}, {reg.group(2)} at {reg.group(3)} until {reg.group(4)}, "
               f"{reg.group(5)} at {reg.group(6)}; a lottery then picks the speakers" if reg else "")
    committee = re.sub(r"\s+meeting$", "", _plain(name.group(1)), flags=re.I)
    return {
        "id": "cps-" + path.strip("/").replace("/details/", "-"), "jurisdiction": "cps", "chamber": "other",
        "committee": "Chicago Board of Education" if committee.lower() == "board"
                     else f"Board of Education: {committee}",
        "title": subject, "scheduled_iso": iso, "scheduled_display": iso, "timezone": "America/Chicago",
        "location": _plain(location), "status": "canceled" if re.search(r"\bcancel", committee, re.I) else "scheduled",
        "bills": [], "details_url": CPS_BASE + path, "witness_slip_url": None, "source": "cpsboe.org",
    }


def fetch_cps():
    out = []
    for lst in CPS_LISTS:
        for path in parse_cps_list(fetch_text(CPS_BASE + lst) or "")[:30]:
            rec = parse_cps_meeting(fetch_text(CPS_BASE + path) or "", path)
            if rec:
                out.append(rec)
            time.sleep(0.5)
    return out


# --------------------------------------------------------------------------- #
# Chicago Transit Board (CTA): its notices table and its board meeting dates (transitchicago.com)
# --------------------------------------------------------------------------- #
# The notices page is a table of meetings (date/time, name, place) with each one's own notice and
# agenda PDFs, posted as a meeting nears. The board page lists the year's regular board meeting
# dates (with a time only when it changed); a date not yet in the table links the board page as its
# source, with no time until one is posted.
CTA_BASE = "https://www.transitchicago.com"
CTA_NOTICES = CTA_BASE + "/board/notices-agendas-minutes/"
CTA_BOARD = CTA_BASE + "/board/"


def parse_cta_notices(html_text, today):
    """The notices table -> hearing records dated today or later. Pure."""
    out = []
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", html_text or "", re.S):
        cells = re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)
        if len(cells) < 5:
            continue
        m = re.search(r"(\d{2})/(\d{2})/(\d{4})(?:\s*(?:<br\s*/?>)?\s*(\d{1,2}):(\d\d)\s*([AP])\.?M\.?)?", cells[0], re.I)
        if not m:
            continue
        day = f"{m.group(3)}-{m.group(1)}-{m.group(2)}"
        if day < today:
            continue
        hh = (int(m.group(4)) % 12 + (12 if m.group(6).upper() == "P" else 0)) if m.group(4) else 0
        iso = f"{day}T{hh:02d}:{m.group(5) or '00'}:00"
        docs = {_plain(label).lower(): urllib.parse.urljoin(CTA_BASE, html.unescape(href))
                for href, label in re.findall(r'<a href="([^"]+)"[^>]*>(.*?)</a>', cells[4])}
        link = docs.get("meeting notice") or docs.get("agenda") or next(iter(docs.values()), None)
        full = _plain(cells[2])
        name = re.sub(r"\s*\((rescheduled|change|revised|amended)[^)]*\)\s*$", "", full, flags=re.I)
        regular = re.match(r"regular board meeting of the chicago transit board", name, re.I)
        committee = "Chicago Transit Board" if regular else re.sub(r"^Meeting of the\s+", "", name)
        key = f"cta-{day.replace('-', '')}-{re.sub(r'[^a-z0-9]+', '-', committee.lower()).strip('-')[:40]}"
        prior = next((h for h in out if h["id"] == key), None)
        if prior:                               # a reschedule notice for a meeting already listed: one row
            if full == name and link:           # the meeting's own notice wins over the change notice
                prior["details_url"] = link
            if m.group(4) and prior["scheduled_iso"].endswith("T00:00:00"):
                prior["scheduled_iso"] = prior["scheduled_display"] = iso
            continue
        out.append({
            "id": key, "jurisdiction": "cta", "chamber": "other", "committee": committee,
            "title": "Regular board meeting" if regular else "", "scheduled_iso": iso, "scheduled_display": iso, "timezone": "America/Chicago",
            "location": _plain(re.sub(r"<br\s*/?>", ", ", cells[3])).strip(" ,"),
            "status": "canceled" if re.search(r"cancel", name, re.I) else "scheduled", "bills": [],
            "details_url": link, "witness_slip_url": None, "source": "transitchicago.com",
            **({} if link else {"calendar_url": CTA_NOTICES}),
        })
    return out


def parse_cta_board_dates(html_text, today):
    """The board page's regular meeting dates -> hearing records dated today or later. Pure."""
    t = _plain(html_text or "")
    out = []
    for wd, mon, d, y, tm in re.findall(r"(MONDAY|TUESDAY|WEDNESDAY|THURSDAY|FRIDAY),\s+([A-Z]+)\s+(\d{1,2}),\s+(\d{4})"
                                        r"(?:,\s*(\d{1,2}(?::\d\d)?\s*[ap]m))?", t):
        if mon.lower() not in _MONTH_FULL:
            continue
        day = f"{y}-{_MONTH_FULL.index(mon.lower()) + 1:02d}-{int(d):02d}"
        if day < today:
            continue
        hm = re.match(r"(\d{1,2})(?::(\d\d))?\s*([ap])m", tm or "", re.I)
        hh = (int(hm.group(1)) % 12 + (12 if hm.group(3).lower() == "p" else 0)) if hm else 0
        iso = f"{day}T{hh:02d}:{(hm.group(2) or '00') if hm else '00'}:00"
        out.append({
            "id": f"cta-{day.replace('-', '')}-board", "jurisdiction": "cta", "chamber": "other",
            "committee": "Chicago Transit Board", "title": "Regular board meeting", "scheduled_iso": iso,
            "scheduled_display": iso, "timezone": "America/Chicago",
            "location": "CTA headquarters, 567 W. Lake St., 2nd floor Board Room", "status": "scheduled", "bills": [],
            "details_url": None, "calendar_url": CTA_BOARD, "witness_slip_url": None, "source": "transitchicago.com",
        })
    return out


def fetch_cta(now):
    today = now.strftime("%Y-%m-%d")
    notices = parse_cta_notices(fetch_text(CTA_NOTICES) or "", today)
    board = parse_cta_board_dates(fetch_text(CTA_BOARD) or "", today)
    # A regular board date the notices table already lists (as a Board meeting that day) isn't repeated.
    posted = {(h["scheduled_iso"][:10]) for h in notices if re.search(r"\bboard\b", h["committee"], re.I)}
    return notices + [h for h in board if h["scheduled_iso"][:10] not in posted]


# --------------------------------------------------------------------------- #
# Oregon: the Legislature's own open data feed (OData, keyless)
# --------------------------------------------------------------------------- #
# api.oregonlegislature.gov publishes the same records OLIS shows: every committee meeting
# (with its own agenda link), each committee's name and chamber, and each agenda item with its
# type ("Public Hearing", "Work Session", "Informational Meeting") and bill. Open States' Oregon
# scraper finds no meetings (Nov 2026), so this reader covers Oregon and Open States' run skips it.
OR_API = "https://api.oregonlegislature.gov/odata/odataservice.svc/"
OR_TOPICS_MAX = 4


def _or_q(entity, flt, top=500):
    return OR_API + entity + "?" + urllib.parse.urlencode({"$format": "json", "$filter": flt, "$top": str(top)})


def parse_or_meetings(meetings_json, items_json, committees_jsons):
    """Oregon's meetings + agenda items + committees (JSON text) -> hearing records. Pure."""
    def rows(t):
        try:
            return json.loads(t or "{}").get("value", [])
        except ValueError:
            return []
    names = {}
    for t in committees_jsons:
        for c in rows(t):
            names[(c.get("SessionKey"), c.get("CommitteeCode"))] = c
    agenda = {}
    for it in rows(items_json):
        agenda.setdefault((it.get("SessionKey"), it.get("CommitteCode"), it.get("MeetingDate")), []).append(it)
    out = []
    for m in rows(meetings_json):
        sess, code, when = m.get("SessionKey"), m.get("CommitteeCode"), m.get("MeetingDate") or ""
        if not (sess and code and re.match(r"\d{4}-\d\d-\d\dT\d\d:\d\d", when)):
            continue
        c = names.get((sess, code), {})
        items = sorted(agenda.get((sess, code, when), []), key=lambda x: int(x.get("PrintOrder") or 0))
        bills, topics, hearing = [], [], False
        for it in items:
            pre, num = (it.get("MeasurePrefix") or "").strip(), it.get("MeasureNumber")
            if (it.get("MeetingType") or "").lower() == "public hearing":
                hearing = True
            if pre and num:
                bid = f"{pre}{num}"
                if bid not in {b["id"] for b in bills}:
                    bills.append({"id": bid, "slips": None,
                                  "url": f"https://olis.oregonlegislature.gov/liz/{sess}/Measures/Overview/{bid}"})
            topic = _plain((it.get("Comments") or "").split("\n")[0]) or (f"{pre} {num}" if pre and num else "")
            if topic and topic not in topics:
                topics.append(topic)
        invited = any(re.fullmatch(r"invited (speakers|testimony) only\.?", t, re.I) for t in topics)
        topics = [t for t in topics if not re.fullmatch(r"invited (speakers|testimony) only\.?", t, re.I)]
        title = "; ".join(topics[:OR_TOPICS_MAX]) + (" …" if len(topics) > OR_TOPICS_MAX else "")
        if invited:                                    # the public can watch but not testify
            title = (title + " " if title else "") + "(invited speakers only)"
        if hearing:
            title = "Public hearing" + (": " + title if title else "")
        house = (c.get("HouseOfAction") or "").upper()
        rec = {
            "id": f"or-{sess}-{code}-{re.sub(r'[^0-9]', '', when)[:12]}".lower(), "jurisdiction": "or",
            "chamber": {"H": "house", "S": "senate", "J": "joint"}.get(house, "other"),
            "committee": c.get("CommitteeName") or code, "title": title,
            "scheduled_iso": when[:19], "scheduled_display": when[:19], "timezone": "America/Los_Angeles",
            "location": " · ".join(x for x in (m.get("Location"), "Oregon State Capitol, Salem") if x),
            "status": "canceled" if re.search(r"cancel", m.get("MeetingStatus") or "", re.I) else "scheduled",
            "bills": bills, "witness_slip_url": None, "source": "oregonlegislature.gov",
        }
        if (m.get("AgendaUrl") or "").startswith("https://"):
            rec["details_url"] = m["AgendaUrl"]           # this meeting's own agenda on OLIS
        out.append(rec)
    return out


def fetch_or(now):
    """Upcoming Oregon committee meetings from the Legislature's open data. Fail-soft."""
    since = now.strftime("%Y-%m-%dT00:00:00")
    meetings = fetch_text(_or_q("CommitteeMeetings", f"MeetingDate ge datetime'{since}'")) or ""
    items = fetch_text(_or_q("CommitteeAgendaItems", f"MeetingDate ge datetime'{since}'", 2000)) or ""
    try:
        sessions = sorted({m["SessionKey"] for m in json.loads(meetings or "{}").get("value", [])})
    except (ValueError, KeyError):
        sessions = []
    comms = [fetch_text(_or_q("Committees", f"SessionKey eq '{s}'")) or "" for s in sessions]
    return parse_or_meetings(meetings, items, comms)


# --------------------------------------------------------------------------- #
# Connecticut: the General Assembly's own calendar feed
# --------------------------------------------------------------------------- #
# One request to cga.ct.gov's calendar data returns every event on its Calendar of Events:
# committee meetings ("COM"), public hearings ("PHR"/"PHC"), and building events (flag
# raisings, press conferences, "Organization"/"Legislator") which aren't hearings and are
# skipped. Each event names its committee (office_code), room, and its agenda PDF once posted
# (`url`); with no agenda yet, the row's source is the public Calendar of Events page (never
# the feed itself). The site sends an incomplete certificate chain; fetch_text handles it.
CT_EVENTS = "https://www.cga.ct.gov/basin/api/v1/calendar-events/"
CT_CALENDAR = "https://www.cga.ct.gov/calendarofevents.asp"
CT_BUILDINGS = {"LOB": "Legislative Office Building", "CAPITOL": "State Capitol"}


def parse_ct_events(json_text):
    """Connecticut's calendar feed -> hearing records (committee meetings + public hearings). Pure."""
    try:
        events = json.loads(json_text or "[]")
    except ValueError:
        return []
    out = []
    for e in events if isinstance(events, list) else []:
        kind = (e.get("mtg_type") or "").strip().upper()
        if e.get("mtg_for") != "Committee" and not kind.startswith("PH"):
            continue                                   # flag raisings, press events, building notices
        m = re.match(r"(\d{4}-\d\d-\d\d) (\d\d):(\d\d)", e.get("str_date") or "")
        title = re.sub(r"\s+", " ", e.get("title") or "").strip()
        if not (m and title and e.get("id")):
            continue
        canceled = bool(re.match(r"cancel", title, re.I))
        title = re.sub(r"^cancel+ed:?\s*", "", title, flags=re.I)
        committee = re.sub(r"\s*\((?:[^()]*zoom[^()]*|\d?[A-Z]\d?[A-Z]?)\)\s*$", "", title, flags=re.I).strip()
        room = str(e.get("actualroom") or "").strip()
        building = CT_BUILDINGS.get((e.get("building") or "").strip().upper(), (e.get("building") or "").strip())
        where = []
        if room and not room.upper().startswith("ZOOM"):
            where.append(f"Room {room}")
        if building and where:
            where.append(building + ", Hartford")
        if e.get("location"):
            where.append(_plain(e["location"]))
        agenda = (e.get("url") or "").strip()
        rec = {
            "id": f"ct-cal-{e['id']}", "jurisdiction": "ct",
            "chamber": "joint",                       # Connecticut's committees are joint
            "committee": committee, "title": "Public hearing" if kind.startswith("PH") else "",
            "scheduled_iso": f"{m.group(1)}T{m.group(2)}:{m.group(3)}:00",
            "scheduled_display": f"{m.group(1)}T{m.group(2)}:{m.group(3)}:00",
            "timezone": "America/New_York", "location": " · ".join(where),
            "status": "canceled" if canceled else "scheduled", "bills": [],
            "witness_slip_url": None, "source": "cga.ct.gov",
        }
        if agenda:
            rec["details_url"] = urllib.parse.urljoin("https://www.cga.ct.gov/", agenda)
        else:
            rec["calendar_url"] = CT_CALENDAR
        out.append(rec)
    return out


def fetch_ct():
    return parse_ct_events(fetch_text(CT_EVENTS, timeout=60) or "")


# --------------------------------------------------------------------------- #
# What a meeting is about, read from its own agenda or notice
# --------------------------------------------------------------------------- #
# Many calendars post only a committee name and a room; the agenda says what the meeting is
# about. For an upcoming meeting with no subject whose own link is a document (PDF) or page,
# the refresh reads it once (`agenda_text`) and `parse_agenda_subject` pulls the real topics
# from its agenda: the items after the "AGENDA" heading (numbered, lettered, Roman or bulleted;
# wrapped lines joined), minus routine ones (call to order, roll call, minutes, adjournment …),
# or the business "SCHEDULED FOR …" (Rhode Island). No agenda heading → nothing (never a
# guess from a memo or a page's menus). Read subjects are cached in data/_agendas.json by
# address and re-read after AGENDA_FRESH_DAYS (agendas get revised). Sites that refuse us
# (Hawaii) simply stay without one.
AGENDA_ITEM = re.compile(r"^\(?((?:\d{1,2}|[IVX]{1,5}))[.)]\s+(.+)$|^\(?([A-Ha-h])[.)]\s+(.+)$|^[•▪◦●·-]\s+(.+)$")
AGENDA_ROUTINE = re.compile(
    r"call to order|roll call|^welcome|introductions?\b|\bminutes\b|adjourn|announcement|other business|"
    r"remarks|recess|^opening|^closing|next meeting|pledge|invocation|prayer|convene|committee discussion|"
    r"public (comment|testimony)|^discussion$|^review$|old business|new business|^break\b|lunch|^members?\b", re.I)
# A line that only names a presenter ("Jim Hudson, Secretary, Arkansas Department of Finance",
# "Dr. Jane Roe, Director of …") says who speaks, not what about, so it isn't a topic.
AGENDA_SPEAKER = re.compile(
    r"^(?:(?:Dr|Mr|Mrs|Ms|Hon|Rep|Sen)\.?\s+)?(?:[A-Z][a-zA-Z'’-]+\.?\s+|[A-Z]\.\s*){1,3}[A-Z][a-zA-Z'’-]+"
    r"(?:,?\s+(?:Jr|Sr|II|III|IV)\.?)?,\s+(?:the\s+)?(?:(?:Deputy|Assistant|Associate|Acting|Interim|Executive|Senior|"
    r"Chief|State|General)\s+)*(?:Secretary|Director|Commissioner|Administrator|President|Vice President|Chair|"
    r"Chairman|Chairwoman|Manager|Superintendent|Officer|Counsel|Attorney|Auditor|Treasurer|Coordinator|Analyst|"
    r"Specialist|Supervisor|Chancellor|Dean|Professor|Principal|Partner|Founder|CEO|CFO|COO|CIO|Engineer|Economist|"
    r"Lobbyist|Consultant|Representative|Senator|Member|Staff|Head|Lead|Liaison|Advisor|Adviser)\b")
AGENDA_FRESH_DAYS = 3
AGENDA_MAX_READS = 150          # documents read per refresh, at most


def parse_agenda_subject(text, n=4):
    """An agenda's text -> (its main topics joined, whether it lists public testimony). Pure."""
    lines = [re.sub(r"\s+", " ", l).strip() for l in (text or "").splitlines()]
    lines = [l for l in lines if l]
    start = next((i + 1 for i, l in enumerate(lines)
                  if re.fullmatch(r"(meeting |revised |amended |tentative )?agenda:?|scheduled items", l, re.I)
                  or re.match(r"agenda:\s", l, re.I)), None)
    if start is None:
        return "", False
    top, sub, public, cur = [], [], False, None
    scheduled, top_style = False, None
    for l in lines[start:start + 160]:
        if re.match(r"(senate |house )?(members|staff|non-legislative)\b|testimony submittal|important notice", l, re.I) and (top or sub):
            break
        if re.match(r"scheduled for\b", l, re.I):
            scheduled = True
            continue
        if re.fullmatch(r"hearing item|bill item|item", l, re.I):     # Colorado: the label, then the item
            cur = [top, ""]
            top.append(cur)
            continue
        if cur and cur[1] == "":
            cur[1] = re.sub(r"^\d{1,2}:\d\d\s*[–-]\s*\d{1,2}:\d\d\s*", "", l)
            continue
        m = AGENDA_ITEM.match(l)
        if m:
            style = ("roman" if re.fullmatch(r"[IVX]+", m.group(1)) else "num") if m.group(1) \
                else "letter" if m.group(3) else "bullet"
            top_style = top_style or style        # the first item's style is the top level (A. … then 1. …)
            level = top if style == top_style else sub
            cur = [level, (m.group(2) or m.group(4) or m.group(5)).strip()]
            level.append(cur)
        elif scheduled and not cur and len(l) > 20:
            cur = [top, l]
            top.append(cur)
            cur = None
        elif cur and len(cur[1]) < 200 and not re.match(r"(sen|rep|senator|representative)\.?\s", l, re.I) \
                and not re.search(r"\s{3,}", l) and (l[:1].islower() or not cur[1].rstrip().endswith((".", ")", "]"))):
            cur[1] += " " + l                         # a wrapped line of the same item
    def clean(t):
        nonlocal public
        t = re.sub(r"\s*\.{3,}.*$", "", t)              # dotted leaders and the presenter after them
        t = re.sub(r"\s*\[(exhibit|tab|attachment)[^\]]*\]", "", t, flags=re.I)
        t = t.strip(" .:;")
        if re.search(r"public (comment|testimony)", t, re.I):
            public = True
        if len(t) > 110:                              # one topic, not a paragraph
            t = t[:109].rsplit(" ", 1)[0] + "…"
        return "" if (len(t) < 4 or AGENDA_ROUTINE.search(t) or AGENDA_SPEAKER.match(t)) else readable(t)
    topics = []
    for group in (top, sub) if len([1 for _, t in top if clean(t)]) < 2 else (top,):
        for _, t in group:
            t = clean(t)
            if t and t not in topics:
                topics.append(t)
    return "; ".join(topics[:n]) + (" …" if len(topics) > n else ""), public


def agenda_text(url):
    """Live: a PDF through pdftotext, or a page's visible text. '' on any failure."""
    if re.search(r"\.pdf(\?|$)|FTPDocument|/files/\d+\.PDF|/pdf/", url, re.I):
        return pdf_text(url)
    raw = fetch_text(url)
    if not raw:
        return ""
    raw = re.sub(r"(?is)<(script|style|nav|header|footer)\b.*?</\1>", " ", raw)
    return html.unescape(re.sub(r"<[^>]+>", "\n", raw))


GONE_STATUS = (404, 410)
# Where to send a reader when a meeting's own page or file is gone and the place's records carry
# no calendar of their own: each place's official meeting calendar.
PLACE_CALENDARS = {"ky": "https://apps.legislature.ky.gov/legislativecalendar",
                   "nj": "https://www.njleg.state.nj.us/legislative-calendar"}
# A data-download page is a scraper's source, not a calendar a reader can use (New Jersey's
# Open States source was its "downloads.asp" file list).
_NOT_CALENDAR = re.compile(r"/downloads?(\.aspx?)?(\?|#|$)|^ftp://", re.I)


def calendar_for(code, url):
    """The calendar link to show: the source's own, unless it's a data-download page."""
    return PLACE_CALENDARS.get(code) if (not url or _NOT_CALENDAR.search(url)) else url


def link_gone(url, timeout=20):
    """True only when the server says the page is gone (404/410), asked twice (HEAD, then GET).
    Timeouts, blocks and errors count as fine: a link is never dropped on a guess."""
    for method in ("HEAD", "GET"):
        req = urllib.request.Request(url, method=method, headers={"user-agent": UA, "accept": "*/*"})
        try:
            with _open(req, timeout):
                return False
        except urllib.error.HTTPError as e:
            if e.code not in GONE_STATUS:
                return False
        except Exception:  # noqa: BLE001 - network trouble isn't "gone"
            return False
    return True


def drop_dead_links(hearings, now, gone=link_gone):
    """An upcoming meeting whose own link is gone (its agenda renamed after a reschedule) links its
    place's official calendar instead, labelled as the source, so no row offers a dead link."""
    today = now.strftime("%Y-%m-%d")
    for h in hearings:                       # saved copies may carry a download page as their "calendar"
        if h.get("calendar_url") and _NOT_CALENDAR.search(h["calendar_url"]):
            h["calendar_url"] = calendar_for(h["jurisdiction"], h["calendar_url"])
    cals = collections.defaultdict(collections.Counter)
    for h in hearings:
        if h.get("calendar_url") and not is_feed(h["calendar_url"]):
            cals[h["jurisdiction"]][h["calendar_url"]] += 1
    rows = [h for h in hearings if h.get("details_url") and h["jurisdiction"] != "us"
            and (h.get("scheduled_iso") or "")[:10] >= today]
    urls = list(dict.fromkeys(h["details_url"] for h in rows))
    with ThreadPoolExecutor(max_workers=8) as pool:
        dead = {u for u, g in zip(urls, pool.map(gone, urls)) if g}
    for h in rows:
        if h["details_url"] in dead:
            print(f"link gone, using the calendar: {h['details_url']}", file=sys.stderr)
            h["details_url"] = None
            cal = (cals[h["jurisdiction"]].most_common(1) or [(PLACE_CALENDARS.get(h["jurisdiction"]), 0)])[0][0]
            if cal:
                h["calendar_url"] = cal
    return len(dead)


def add_agenda_subjects(hearings, data_dir, now, read=agenda_text):
    """Give upcoming meetings without a subject the topics from their own agenda. Cached."""
    p = Path(data_dir) / "_agendas.json" if data_dir else None
    try:
        cache = json.loads(p.read_text()) if p else {}
    except (OSError, ValueError):
        cache = {}
    today = now.strftime("%Y-%m-%d")
    want = [h for h in hearings if not h.get("title") and h.get("details_url") and h["jurisdiction"] not in ("us",)
            and (h.get("scheduled_iso") or "")[:10] >= today and not is_feed(h["details_url"])]
    stale = lambda u: u not in cache or cache[u][1] < (now - timedelta(days=AGENDA_FRESH_DAYS)).strftime("%Y-%m-%d")
    todo = list(dict.fromkeys(h["details_url"] for h in want if stale(h["details_url"])))[:AGENDA_MAX_READS]
    with ThreadPoolExecutor(max_workers=6) as pool:
        for url, text in zip(todo, pool.map(read, todo)):
            if text:                                       # an unreadable document is retried next time
                cache[url] = [list(parse_agenda_subject(text)), today]
    n = 0
    for h in want:
        got = cache.get(h["details_url"])
        if got and got[0][0]:
            h["title"] = "On the agenda: " + got[0][0]
            n += 1
    if p:
        live = {h["details_url"] for h in want}
        p.write_text(_dump({u: v for u, v in sorted(cache.items()) if u in live}))
    return n


# --------------------------------------------------------------------------- #
# U.S. Congress committee hearings (code "usa", Govbot's code for federal bills)
# --------------------------------------------------------------------------- #
# Read straight from each chamber's own published schedule, no key and no API:
# * Senate: senate.gov's committee schedule file (hearings.xml), one request.
# * House: the Clerk's committee repository (docs.house.gov). Its week calendar lists
#   each meeting; each meeting page's "Download Meeting XML" button (an ASP.NET form that
#   posts back to the page) returns that meeting as public-domain XML. We press it.
SENATE_XML = "https://www.senate.gov/general/committee_schedules/hearings.xml"
SENATE_SCHEDULE = "https://www.senate.gov/committees/hearings_meetings.htm"   # the Senate's schedule page
HOUSE_WEEK = "https://docs.house.gov/Committee/Calendar/ByWeek.aspx?WeekOf={}"
HOUSE_EVENT = "https://docs.house.gov/Committee/Calendar/ByEvent.aspx?EventID={}"
HOUSE_WEEKS = 4                  # committees post notices about a week ahead
HOUSE_MAX = 200                  # meetings read per run, at most
CONGRESS_TZ = "America/New_York"
HOUSE_BUILDINGS = {"CAPITOL": "U.S. Capitol", "CVC": "Capitol Visitor Center",
                   "RHOB": "Rayburn House Office Building", "LHOB": "Longworth House Office Building",
                   "CHOB": "Cannon House Office Building", "FHOB": "Ford House Office Building",
                   "OHOB": "O'Neill House Office Building"}
# Congress.gov's own page for a bill, by the bill's type.
_CG_TYPE = {"HR": "house-bill", "S": "senate-bill", "HJRES": "house-joint-resolution",
            "SJRES": "senate-joint-resolution", "HCONRES": "house-concurrent-resolution",
            "SCONRES": "senate-concurrent-resolution", "HRES": "house-resolution",
            "SRES": "senate-resolution"}
_CONGRESS_BILL_RE = re.compile(
    r"\b(H\.\s?R\.|S\.|H\.\s?J\.\s?Res\.|S\.\s?J\.\s?Res\.|H\.\s?Con\.\s?Res\.|"
    r"S\.\s?Con\.\s?Res\.|H\.\s?Res\.|S\.\s?Res\.)\s?(\d{1,5})\b", re.I)


def congress_number(day):
    """'2026-12-01' -> 119 (a new Congress starts January 3 of each odd year)."""
    y, m, d = (int(x) for x in day[:10].split("-"))
    if m == 1 and d < 3:
        y -= 1
    return (y - 1789) // 2 + 1


def congress_bill(kind, num, congress):
    """('H.R.', '2347', 119) -> {"id": "HR2347", "url": congress.gov page}."""
    k = re.sub(r"[\s.]", "", kind).upper()
    return {"id": f"{k}{int(num)}", "slips": None,
            "url": f"https://www.congress.gov/bill/{congress}th-congress/{_CG_TYPE[k]}/{int(num)}"
            if k in _CG_TYPE else None}


def congress_bills(text, congress):
    out, seen = [], set()
    for kind, num in _CONGRESS_BILL_RE.findall(text or ""):
        b = congress_bill(kind, num, congress)
        if b["id"] not in seen:
            seen.add(b["id"])
            out.append(b)
    return out


def parse_senate_hearings(xml_text):
    """senate.gov hearings.xml -> hearing records. Pure."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    out = []
    for m in root.findall("meeting"):
        g = lambda tag: re.sub(r"\s+", " ", m.findtext(tag) or "").strip()
        ident, day = g("identifier"), g("date_iso_8601")
        if not ident or not day or not g("committee"):
            continue                        # "No committee hearings scheduled" rows
        time = g("time_iso_8601") or "00:00:00"
        committee = "Senate " + g("committee") + (f" · {g('sub_cmte')}" if g("sub_cmte") else "")
        matter = g("matter")
        kind = g("type")
        congress = congress_number(day)
        bills = []
        for doc in m.findall("Documents/AssociatedDocument"):
            pre = re.sub(r"[\s.]", "", doc.get("document_prefix") or "").upper()
            if pre in _CG_TYPE and (doc.get("document_num") or "").strip().isdigit():
                b = congress_bill(pre, doc.get("document_num").strip(), int(doc.get("congress") or congress))
                if b["id"] not in {x["id"] for x in bills}:
                    bills.append(b)
        bills += [b for b in congress_bills(matter, congress) if b["id"] not in {x["id"] for x in bills}]
        video = g("video_url")
        out.append({
            "id": f"usa-senate-{ident}", "jurisdiction": "usa", "chamber": "senate",
            "committee": committee,
            "title": (f"{kind}: " if kind else "") + matter,
            "scheduled_iso": f"{day}T{time[:8]}", "scheduled_display": f"{day}T{time[:8]}",
            "timezone": CONGRESS_TZ,
            "location": (g("room") + " · " if g("room") else "") + "U.S. Capitol complex, Washington, DC",
            "status": "canceled" if re.search(r"\b(cancel|postpone)", matter + kind, re.I) else "scheduled",
            "bills": bills, "witness_slip_url": None, "source": "senate.gov",
        })
        # The hearing's own page on senate.gov is its video page; without one, no link
        # (the Senate's schedule has no other page per hearing).
        if video.startswith("https://www.senate.gov/"):
            out[-1]["details_url"] = video
        else:
            out[-1]["calendar_url"] = SENATE_SCHEDULE
    return out


def parse_house_week(page_html):
    """A docs.house.gov week calendar page -> its meetings' EventIDs, in order. Pure."""
    seen, out = set(), []
    for eid in re.findall(r"ByEvent\.aspx\?EventID=(\d+)", page_html or ""):
        if eid not in seen:
            seen.add(eid)
            out.append(eid)
    return out


def parse_house_meeting(xml_text, event_id):
    """One House meeting's XML (the "Download Meeting XML" file) -> a hearing record. Pure."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return None
    det = root.find("meeting-details")
    if det is None:
        return None
    g = lambda path: re.sub(r"\s+", " ", det.findtext(path) or "").strip()
    day = g("meeting-date/calendar-date")
    if not day:
        return None
    time = g("meeting-date/start-time") or "00:00:00"
    committees = [re.sub(r"\s+", " ", c.text or "").strip()
                  for c in det.findall("committees/committee-name") if (c.text or "").strip()]
    subs = [c for c in det.findall("subcommittees/committee-name") if (c.text or "").strip()]
    if not committees and subs:              # a subcommittee meeting names its parent
        committees = [subs[0].get("parent-name") or ""]
    committee = "House " + (committees[0] or "committee") + \
        (" · " + re.sub(r"\s+", " ", subs[0].text).strip() if subs else "")
    room, building = g("meeting-location/capitol-complex/room"), g("meeting-location/capitol-complex/building")
    building = HOUSE_BUILDINGS.get(building.upper(), building.title()) if building != "Select one" else ""
    where = " · ".join(x for x in (room, building) if x) or g("meeting-location/other-location") or ""
    title = g("meeting-title")
    status = (root.findtext("current-status") or "").strip().upper()
    congress = int(root.get("congress-num") or congress_number(day))
    bills, seen = [], set()
    # Bills on the agenda: the "BR" documents link each bill's text on govinfo.gov
    # (BILLS-119hr2347eas -> HR2347); the title catches any the documents don't.
    for doc in root.findall("meeting-documents/meeting-document"):
        for f in doc.findall("files/file"):
            m = re.search(r"BILLS-(\d+)(hr|s|hjres|sjres|hconres|sconres|hres|sres)(\d+)", f.get("doc-url") or "")
            if m:
                b = congress_bill(m.group(2), m.group(3), int(m.group(1)))
                if b["id"] not in seen:
                    seen.add(b["id"])
                    bills.append(b)
    for b in congress_bills(title, congress):
        if b["id"] not in seen:
            seen.add(b["id"])
            bills.append(b)
    if status in ("P",):
        title = "Postponed: " + title
    return {
        "id": f"usa-house-{event_id}", "jurisdiction": "usa", "chamber": "house",
        "committee": committee, "title": title,
        "scheduled_iso": f"{day}T{time[:8]}", "scheduled_display": f"{day}T{time[:8]}",
        "timezone": CONGRESS_TZ,
        "location": (where + " · " if where else "") + "Washington, DC",
        "status": "canceled" if status in ("C", "P", "X") else "scheduled",
        "bills": bills, "details_url": HOUSE_EVENT.format(event_id),
        "witness_slip_url": None, "source": "docs.house.gov",
    }


def _house_meeting_xml(event_id):
    """Press the meeting page's "Download Meeting XML" button: GET the page, then post its
    form back with that button as the target. None on any failure."""
    import html as H
    import http.cookiejar
    url = HOUSE_EVENT.format(event_id)
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    op.addheaders = [("User-Agent", UA)]
    try:
        page = op.open(url, timeout=FETCH_TIMEOUT).read().decode("utf-8", "replace")
        form = {k: H.unescape(v) for k, v in re.findall(
            r'<input type="hidden" name="([^"]+)" id="[^"]*" value="([^"]*)"', page)}
        if "__VIEWSTATE" not in form:
            return None
        form.update(__EVENTTARGET="ctl00$MainContent$LinkButtonDownloadMtgXML", __EVENTARGUMENT="")
        with op.open(url, data=urllib.parse.urlencode(form).encode(), timeout=FETCH_TIMEOUT) as r:
            body = r.read().decode("utf-8", "replace")
        return body if "<committee-meeting" in body else None
    except Exception as err:  # network, TLS, timeout: that meeting is skipped
        print(f"warning: House meeting {event_id}: {err}", file=sys.stderr)
        return None


def fetch_usa(now):
    """Congress: the Senate's schedule + the House's next HOUSE_WEEKS weeks. Fail-soft."""
    hearings = parse_senate_hearings(fetch_text(SENATE_XML) or "")
    sunday = (now - timedelta(days=(now.weekday() + 1) % 7)).date()
    ids = []
    for w in range(HOUSE_WEEKS):
        a = sunday + timedelta(days=7 * w)
        b = a + timedelta(days=6)
        week = f"{a:%m%d%Y}_{b:%m%d%Y}"
        for eid in parse_house_week(fetch_text(HOUSE_WEEK.format(week)) or ""):
            if eid not in ids:
                ids.append(eid)
    with ThreadPoolExecutor(max_workers=4) as pool:
        xmls = list(pool.map(_house_meeting_xml, ids[:HOUSE_MAX]))
    for eid, xml in zip(ids, xmls):
        rec = parse_house_meeting(xml, eid) if xml else None
        if rec:
            hearings.append(rec)
    print(f"Congress: {len(hearings)} meetings ({len(ids)} House on the calendar)", file=sys.stderr)
    return hearings


# --------------------------------------------------------------------------- #
# Every other state: Open States' open-source meeting scrapers, run by us
# --------------------------------------------------------------------------- #
# The refresh workflow runs Open States' "events" scrapers (github.com/openstates/
# openstates-scrapers, the project Govbot's bill data comes from) in their Docker image.
# Each one reads its legislature's own website (committee calendars, agenda pages,
# PDFs), so nothing here depends on anyone's API staying up: it's open-source code we
# run ourselves. They write one Open Civic Data event per meeting to
# <dir>/<code>/event_*.json, and the workflow drops an "_ok" file beside them when the
# scraper finished. These functions only read those files (standard library only).

# Each place's legislature meets at its capital; the scrapers give UTC times.
STATE_TZ = {
    "al": "America/Chicago", "ak": "America/Anchorage", "az": "America/Phoenix",
    "ar": "America/Chicago", "ca": "America/Los_Angeles", "co": "America/Denver",
    "ct": "America/New_York", "de": "America/New_York", "dc": "America/New_York",
    "fl": "America/New_York", "ga": "America/New_York", "hi": "Pacific/Honolulu",
    "id": "America/Boise", "il": "America/Chicago", "in": "America/Indiana/Indianapolis",
    "ia": "America/Chicago", "ks": "America/Chicago", "ky": "America/New_York",
    "la": "America/Chicago", "me": "America/New_York", "md": "America/New_York",
    "ma": "America/New_York", "mi": "America/Detroit", "mn": "America/Chicago",
    "ms": "America/Chicago", "mo": "America/Chicago", "mt": "America/Denver",
    "ne": "America/Chicago", "nv": "America/Los_Angeles", "nh": "America/New_York",
    "nj": "America/New_York", "nm": "America/Denver", "ny": "America/New_York",
    "nc": "America/New_York", "nd": "America/Chicago", "oh": "America/New_York",
    "ok": "America/Chicago", "or": "America/Los_Angeles", "pa": "America/New_York",
    "ri": "America/New_York", "sc": "America/New_York", "sd": "America/Chicago",
    "tn": "America/Chicago", "tx": "America/Chicago", "ut": "America/Denver",
    "vt": "America/New_York", "va": "America/New_York", "wa": "America/Los_Angeles",
    "wv": "America/New_York", "wi": "America/Chicago", "wy": "America/Denver",
    "gu": "Pacific/Guam", "mp": "Pacific/Saipan", "vi": "America/St_Thomas",
    "pr": "America/Puerto_Rico", "as": "Pacific/Pago_Pago", "chi": "America/Chicago",
}
OS_TITLE_MAX = 600
_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def _os_chamber(name):
    """House / Senate / joint from a committee name; "other" when it doesn't say."""
    n = (name or "").lower()
    if re.search(r"\b(joint|conference|interim)\b", n):
        return "joint"
    if re.search(r"\bsenate\b", n):
        return "senate"
    if re.search(r"\b(house|assembly|delegates)\b", n):
        return "house"
    return "other"


def _os_bill_id(name):
    """'HB 1234' / 'S.B. 12' / 'HJR 3' -> 'HB1234' / 'SB12' / 'HJR3'; None if it isn't one."""
    s = re.sub(r"[\s.\-]", "", name or "").upper()
    return s if re.fullmatch(r"[A-Z]{1,6}\d{1,6}[A-Z]?", s) else None


# Every hearing links straight to its own official page (or its own agenda / notice), never
# a calendar, schedule or list of meetings. A link counts as the hearing's own when it isn't
# shared with another meeting of the same place and isn't a calendar-type page without a
# meeting id. With nothing better, a row gets no link rather than a calendar.
_GENERIC_LINK = re.compile(
    r"schedule|sched\.|calendar|alis-today|upcominghearings|downloads\.asp|weeklyview|"
    r"meetingslist|meetings\.php|/committees?/?(#|$)|search|committee_bio|"
    r"board\.nsf/public|/committee/\d+/detail", re.I)       # a BoardDocs front page; South Dakota's committee profiles
# An id in the query, or a meeting's own path (Virginia's Commonwealth Calendar /Event/Details/<id>, Alabama's
# /schedule/<id>, Minnesota's /schedule/individual/<id>).
_MEETING_ID = re.compile(r"[?&](id|mtgid|event|eventid|meeting|meetingid|agendaid|key|m)=[^&]*\d|"
                         r"/event/details/\d+|/schedule/(individual/)?\d+(/|$)", re.I)


# Data feeds a scraper reads behind the scenes (JSON, APIs) are never shown as links: people
# land on raw data (Connecticut's commevents.php feed, Nov 2026). Only pages count.
_FEED_LINK = re.compile(r"/api/|commevents\.php|calendar-events|\.json(\?|$)|odataservice|[?&]\$format=|[?&]export=(csv|json|xml)|\.csv(\?|$)", re.I)


_DOCUMENT = re.compile(r"\.(pdf|docx?|html?)(\?|#|$)|/document/", re.I)


def is_feed(url):
    """A data feed (not a page or document a person can open). Georgia serves agenda PDFs
    under /api/document/… — those are documents, so they count."""
    return bool(_FEED_LINK.search(url or "")) and not _DOCUMENT.search(url or "")


def specific_link(url, shared=()):
    """True when url can be one hearing's own page: not shared, not a calendar/list page."""
    if not url or url in shared:
        return False
    return not _GENERIC_LINK.search(url) or bool(_MEETING_ID.search(url))


def _os_link_candidates(ev):
    """An event's links, best first: its own pages, then its agenda / notice, then its
    video or audio. Relative links are resolved against its first source."""
    base = next((x.get("url") for x in ev.get("sources") or [] if x.get("url")), "")
    fix = lambda u: urllib.parse.urljoin(base, u) if u and not u.startswith("http") else u
    pages = [fix(x.get("url")) for x in (ev.get("sources") or []) + (ev.get("links") or [])]
    docs = [fix(l.get("url")) for d in ev.get("documents") or []
            if re.search(r"agenda|notice|hearing", (d.get("note") or "") + " " +
                         " ".join(l.get("url") or "" for l in d.get("links") or []), re.I)
            for l in d.get("links") or []]
    media = [fix(l.get("url")) for m in ev.get("media") or [] for l in m.get("links") or []]
    return [u for u in pages + docs + media if (u or "").startswith(("http://", "https://")) and not is_feed(u)]


# Readable names and places. Some calendars write everything in capitals ("INTERIM JOINT
# COMMITTEE ON TRANSPORTATION"); those read better in title case, keeping real acronyms
# (ALC, PEER, LOB, IOREBTA) and short connecting words lower-case.
_SMALL_WORDS = {"a", "an", "and", "as", "at", "by", "for", "from", "in", "of", "on", "or", "the", "to", "via", "with"}
_SHORT_WORDS = {"room", "hall", "unit", "lane", "game", "fish", "west", "east", "main", "blvd", "ave", "st", "dr", "rd",
                "new", "old", "law", "aid", "air", "art", "arts", "care", "farm", "food", "gun", "land", "life", "oil",
                "pay", "rule", "rules", "tax", "work", "zoom", "only", "rd.", "st.", "ste", "fl", "bldg", "off", "sw",
                "ne", "nw", "se"}


def readable(text):
    """Title-case text written all in capitals; leave mixed-case text alone."""
    letters = [c for c in text or "" if c.isalpha()]
    if len(letters) < 6 or sum(c.isupper() for c in letters) / len(letters) < 0.8:
        return text or ""
    out = []
    for i, w in enumerate(re.split(r"(\s+|-|/|\()", text)):
        core = re.sub(r"[^A-Za-z.]", "", w).lower()
        if not core:
            out.append(w)
        elif i and core in _SMALL_WORDS:
            out.append(w.lower())
        elif len(core) <= 4 and core not in _SHORT_WORDS and core not in _SMALL_WORDS and not core.endswith("."):
            out.append(w)                                # an acronym: ALC, PEER, LOB
        elif len(core) > 4 and not re.search(r"[aeiouy]", core):
            out.append(w)                                # IOREBTA-like codes without vowels stay
        else:
            out.append(w[:1].upper() + w[1:].lower() if w[:1].isalpha() else w[:2] + w[2:].lower())
    return "".join(out)


def tidy_place(loc, code):
    """A room that says what it is: "329 VIA VIDEOCONFERENCE" (Hawaii) -> "Room 329, Hawaii State
    Capitol · also by videoconference". Returns (location, canceled) — some calendars put
    "Canceled!" in the room ("Annex Room 154 Canceled!", Kentucky)."""
    canceled = bool(re.search(r"\bcancel+ed\b", loc or "", re.I))
    loc = re.sub(r"\s*\bcancel+ed\b!?\s*", " ", loc or "", flags=re.I).strip(" ,-·")
    video = bool(re.search(r"\bvia video ?conference\b", loc, re.I))
    loc = re.sub(r"\s*\bvia video ?conference\b", "", loc, flags=re.I).strip(" ,-·")
    if code == "hi" and re.fullmatch(r"\d{3}[A-Z]?", loc):
        loc = f"Room {loc}, Hawaii State Capitol, Honolulu"
    loc = readable(loc)
    if video:
        loc = (loc + " · also by videoconference") if loc else "By videoconference"
    return loc, canceled


def _os_junk_name(name):
    """A scraper that misread its source: a "meeting" named after a time of day or a
    table header (Mississippi's agenda PDF, Nov 2026). Such rows are dropped, never shown."""
    return bool(re.fullmatch(r"\d{1,2}(:\d\d)?\s*[ap]\.?m\.?", name, re.I)) \
        or name.lower() in ("presenter / organization",)


def _plain(text):
    """Source text as plain words: tags dropped, entities (&#58;) decoded, spaces collapsed.
    (The page still sets it with textContent; this is for readability, not safety.)"""
    import html
    lines = [html.unescape(re.sub(r"<[^>]+>", " ", x)).strip() for x in (text or "").splitlines()]
    # A line that is only a link's label ("(Agenda)", "(View Meeting)") lost its link here.
    lines = [x for x in lines if x and not re.fullmatch(r"(\([^)]*\)\s*)+", x)]
    return re.sub(r"\s+", " ", " ".join(lines)).strip()


def parse_os_event(json_text, code):
    """One Open States event file -> a hearing record (schema shape), or None.
    Pure: no network, no clock."""
    try:
        ev = json.loads(json_text)
    except ValueError:
        return None
    name = _plain(ev.get("name"))
    start = ev.get("start_date") or ""
    if not name or not start or _os_junk_name(name):
        return None
    tz = STATE_TZ.get(code, "America/New_York")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", start):          # a date with no time posted
        y, mo, d = (int(x) for x in start.split("-"))
        iso = f"{start}T00:00:00"
        display = f"{_MONTHS[mo - 1]} {d}, {y} · time not posted"
    else:
        try:
            dt = datetime.fromisoformat(start.replace("Z", "+00:00"))
        except ValueError:
            return None
        if dt.tzinfo is not None:
            from zoneinfo import ZoneInfo
            dt = dt.astimezone(ZoneInfo(tz))
        iso = dt.strftime("%Y-%m-%dT%H:%M:%S")
        display = iso
        if iso.endswith("T00:00:00"):         # local midnight = the source gave no time (NJ)
            display = f"{_MONTHS[dt.month - 1]} {dt.day}, {dt.year} · time not posted"
    host = next((p.get("name") for p in ev.get("participants") or []
                 if p.get("note") == "host" and p.get("name")), None)
    committee = host or name
    urls = [s.get("url") for s in (ev.get("sources") or []) + (ev.get("links") or [])
            if (s.get("url") or "").startswith(("http://", "https://"))]
    details = urls[0] if urls else None          # only for the id (kept as it always was)
    cands = _os_link_candidates(ev)
    bills, seen = [], set()
    for item in ev.get("agenda") or []:
        for ent in item.get("related_entities") or []:
            bid = _os_bill_id(ent.get("name")) if ent.get("entity_type") == "bill" else None
            if bid and bid not in seen:
                seen.add(bid)
                bills.append({"id": bid, "url": None, "slips": None})
    desc = _plain(ev.get("description"))
    title = desc or (name if name != committee else "")
    # "Meeting of the Assembly Health Committee" says nothing the committee name doesn't.
    if committee.lower() in title.lower() and len(title) < len(committee) + 25:
        title = ""
    if title and title.lower() in committee.lower():   # "Legislative Audit Commission" under "Senate Legislative Audit Commission"
        title = ""
    if len(title) > OS_TITLE_MAX:
        title = title[:OS_TITLE_MAX - 1].rstrip() + "…"
    # A stable id: the scraper's own upstream id when it has one, else the meeting's
    # official page + name + start (Open States' "_id" is new on every run).
    key = ev.get("upstream_id") or (ev.get("extras") or {}).get("agendaId") \
        or f"{details}|{name}|{start}"
    import hashlib
    hid = f"{code}-os-{hashlib.sha1(str(key).encode()).hexdigest()[:12]}"
    loc = _plain((ev.get("location") or {}).get("name"))
    if title == loc:                              # Virginia repeats the place as its description
        title = ""
    loc, loc_canceled = tidy_place(loc, code)
    committee = readable(committee)
    title = readable(title)
    # Hawaii names a joint hearing by its committees' codes ("CPC-JUD-TRN"); say that it is one,
    # and what kind of meeting its notice says it is ("HEARING_…_INFO" = an informational briefing).
    # (Its site refuses our requests, so the notice itself can't be read for full names.)
    if code == "hi" and re.fullmatch(r"[A-Z]{2,4}(-[A-Z]{2,4})*", committee):
        codes = committee.split("-")
        committee = ("Joint hearing of committees " + ", ".join(codes[:-1]) + " and " + codes[-1]) if len(codes) > 1 \
            else f"Committee {codes[0]}"
        if not title and any("_INFO" in (d.get("note") or "").upper() for d in ev.get("documents") or []):
            title = "Informational briefing (the hearing notice has the agenda)"
    rec = {
        "id": hid, "jurisdiction": code, "chamber": _os_chamber(committee),
        "committee": committee, "title": title,
        "scheduled_iso": iso, "scheduled_display": display, "timezone": tz,
        "location": "" if loc.upper() in ("TBD", "TBA") else loc,
        "status": "canceled" if (ev.get("status") or "").startswith("cancel") or loc_canceled else "scheduled",
        "bills": bills, "witness_slip_url": None,
        "source": urllib.parse.urlparse(details).hostname if details else "openstates-scrapers",
        "_links": cands,
    }
    return rec


def _date_tokens(iso):
    """'2026-12-01T…' -> ways a file name writes that day: 12-1-26, 12-01-2026, 20261201, …"""
    y, m, d = int(iso[:4]), int(iso[5:7]), int(iso[8:10])
    return {f"{m}-{d}-{y % 100:02d}", f"{m:02d}-{d:02d}-{y}", f"{m}-{d}-{y}", f"{y}-{m:02d}-{d:02d}",
            f"{m:02d}{d:02d}{y}", f"{y}{m:02d}{d:02d}", f"{m}/{d}/{y}"}


def _set_os_link(rec, shared=()):
    """Set details_url to the first link that is this hearing's own. A link other meetings
    also list still counts when its name carries this meeting's date (Kentucky lists every
    agenda of a committee under each meeting: "12-1-26 Agenda.pdf")."""
    days = _date_tokens(rec["scheduled_iso"]) if rec.get("scheduled_iso") else set()
    dated = lambda u: not _GENERIC_LINK.search(u) and any(t in urllib.parse.unquote(u) for t in days)
    links = [u for u in rec.pop("_links", []) if not is_feed(u)]
    own = next((u for u in links if specific_link(u, shared) or dated(u)), None)
    if own:
        rec["details_url"] = own
    elif links:
        # No page of its own: keep the official listing it came from, shown as its source.
        cal = calendar_for(rec.get("jurisdiction"), links[0])
        if cal:
            rec["calendar_url"] = cal


def load_os_events(os_dir, codes):
    """Read <os_dir>/<code>/event_*.json for each code. Returns (hearings, ok_codes):
    ok_codes are the places whose scraper finished (an "_ok" file), so an empty list
    there means "no meetings posted", not "the scraper broke"."""
    hearings, ok = [], set()
    root = Path(os_dir)
    for code in codes:
        d = root / code
        if not d.is_dir():
            continue
        if (d / "_ok").exists():
            ok.add(code)
        seen, recs = set(), []
        for f in sorted(d.glob("event_*.json")):
            rec = parse_os_event(f.read_text(errors="replace"), code)
            if rec and rec["id"] not in seen:     # one meeting scraped twice is one meeting
                seen.add(rec["id"])
                recs.append(rec)
        # A link more than one meeting uses is a list or calendar page, not a hearing's own.
        uses = {}
        for r in recs:
            for u in set(r["_links"]):
                uses[u] = uses.get(u, 0) + 1
        shared = {u for u, n in uses.items() if n > 1}
        for r in recs:
            _set_os_link(r, shared)
        hearings += [r for r in recs if has_official_link(r)]
    return hearings, ok


def participation_jurisdictions(path):
    """participation.json -> {code: jurisdiction entry}, for places with no entry in
    JURISDICTIONS (every state the Open States scrapers cover)."""
    try:
        rows = json.loads(Path(path).read_text()).get("jurisdictions", [])
    except (OSError, ValueError):
        return {}
    return {r["code"]: {k: r[k] for k in ("code", "name", "participation", "portal_url")}
            for r in rows if r.get("code") and r.get("portal_url")}


# --------------------------------------------------------------------------- #
# data/: every hearing kept in git, like Govbot's bill repos
# --------------------------------------------------------------------------- #
# data/<code>/<id>.json holds one meeting each (minus Govbot's own title/topic
# enrichment, which is Govbot's data, not the source's). Past meetings stay forever, so
# the folder is a history anyone can clone; a run only rewrites a file whose content
# changed. Upcoming meetings that a place's scraper no longer lists (moved or dropped)
# are removed, but only after a run that finished for that place. When a place's
# scraper breaks, its upcoming meetings come from here instead, so an outage never
# empties a state. data/_status.json records each place's last good run.
ARCHIVE_SKIP = {"us"}
# Places our own scrapers cover in full, so Open States' meetings for them are ignored. (Iowa is
# not here: our scraper reads only its public hearings, Open States its committee meetings.)
OS_SKIP = {"il", "wa", "ma", "ak", "or", "ct", "dc", "mi", "vt", "mp", "nc", "oh", "pr", "chi", "cook", "cle", "cpd", "sea", "bos", "den", "atx", "mke", "phx", "dal", "sjc", "oak", "nash", "sac", "kc", "cps", "cta", "us", "usa"}       # federal comment periods are archived by the Federal Register


def _archive_record(h):
    rec = dict(h)
    rec.pop("topics", None)                  # worked out again every run (add_topics)
    rec["bills"] = [{k: v for k, v in b.items() if not k.startswith("govbot_")}
                    for b in h.get("bills", [])]
    return rec


def _dump(obj):
    return json.dumps(obj, indent=2, ensure_ascii=False, sort_keys=True) + "\n"


def archive_hearings(hearings, data_dir, ok_codes, now):
    """Write this run's hearings into data_dir; drop upcoming meetings a finished
    scraper no longer lists. Returns the number of files written."""
    root = Path(data_dir)
    today = now.strftime("%Y-%m-%d")
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    by_code = {}
    for h in hearings:
        if h["jurisdiction"] not in ARCHIVE_SKIP:
            by_code.setdefault(h["jurisdiction"], []).append(h)
    written = 0
    for code in set(by_code) | set(ok_codes):
        if code in ARCHIVE_SKIP:
            continue
        d = root / code
        d.mkdir(parents=True, exist_ok=True)
        current = {h["id"] for h in by_code.get(code, [])}
        if code in ok_codes:
            for f in d.glob("*.json"):
                if f.stem in current or "-os-" not in f.stem:   # only prune what Open States listed
                    continue
                try:
                    old = json.loads(f.read_text())
                except (OSError, ValueError):
                    continue
                if (old.get("scheduled_iso") or "9999")[:10] >= today:
                    f.unlink()
        for h in by_code.get(code, []):
            f = d / f"{h['id']}.json"
            rec = _archive_record(h)
            try:
                rec["first_seen"] = json.loads(f.read_text()).get("first_seen", stamp)
            except (OSError, ValueError):
                rec["first_seen"] = stamp
            text = _dump(rec)
            if not f.exists() or f.read_text() != text:
                f.write_text(text)
                written += 1
    return written


def restore_from_archive(data_dir, codes, now):
    """Upcoming meetings stored in data_dir for these places (their scraper broke)."""
    today = now.strftime("%Y-%m-%d")
    out = []
    for code in codes:
        for f in sorted((Path(data_dir) / code).glob("*.json")):
            try:
                rec = json.loads(f.read_text())
            except (OSError, ValueError):
                continue
            # A saved meeting with no official link at all can't be checked by anyone: leave it out.
            for k in ("details_url", "calendar_url"):     # saved before feeds were ruled out
                if is_feed(rec.get(k)):
                    rec.pop(k)
            if (rec.get("scheduled_iso") or "")[:10] >= today and has_official_link(rec):
                rec.pop("first_seen", None)
                out.append(rec)
    return out


def has_official_link(h):
    """Every hearing shown links somewhere official: its own page, a form, or its source calendar."""
    return any(h.get(k) and not is_feed(h[k]) for k in ("details_url", "witness_slip_url", "calendar_url"))


def update_status(data_dir, attempted, ok_codes, hearings, now):
    """data/_status.json: per place, the last run that finished, how many meetings it
    found, and how many runs in a row have failed since. Returns codes failing 3+ runs."""
    p = Path(data_dir) / "_status.json"
    try:
        status = json.loads(p.read_text())
    except (OSError, ValueError):
        status = {}
    counts = {}
    for h in hearings:
        counts[h["jurisdiction"]] = counts.get(h["jurisdiction"], 0) + 1
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    for code in attempted:
        s = status.setdefault(code, {})
        if code in ok_codes:
            s.update(last_ok=stamp, meetings=counts.get(code, 0), failed_runs=0)
        else:
            s["failed_runs"] = s.get("failed_runs", 0) + 1
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(_dump(dict(sorted(status.items()))))
    return sorted(c for c in attempted if status[c].get("failed_runs", 0) >= 3)


# --------------------------------------------------------------------------- #
# Downloads: CSV for spreadsheets, .ics for calendars (site/downloads/)
# --------------------------------------------------------------------------- #
CSV_COLUMNS = ["jurisdiction", "place", "date", "time", "timezone", "committee", "chamber",
               "title", "location", "status", "bills", "details_url", "first_seen", "id"]


def _csv_cell(v):
    """A cell starting with = + - @ gets a leading ' so a spreadsheet can't run it."""
    s = "" if v is None else str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@") else s


def hearings_csv(rows, names):
    import csv
    import io
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(CSV_COLUMNS)
    for r in rows:
        iso = r.get("scheduled_iso") or ""
        untimed = "time not posted" in (r.get("scheduled_display") or "")
        w.writerow([_csv_cell(x) for x in (
            r["jurisdiction"], names.get(r["jurisdiction"], r["jurisdiction"]),
            iso[:10], "" if untimed else iso[11:16], r.get("timezone"),
            r.get("committee"), r.get("chamber"), r.get("title"), r.get("location"),
            r.get("status"), "; ".join(b["id"] for b in r.get("bills", [])),
            r.get("details_url"), r.get("first_seen"), r["id"])])
    return "﻿" + buf.getvalue()


def _ics_text(s):
    return (s or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,") \
        .replace("\r", "").replace("\n", "\\n")


def _ics_fold(line):
    """Fold a content line at 75 octets (RFC 5545 3.1)."""
    out, b = [], line.encode("utf-8")
    while len(b) > 75:
        cut = 75 if not out else 74
        while cut and (b[cut] & 0xC0) == 0x80:      # don't split a UTF-8 character
            cut -= 1
        out.append(b[:cut].decode("utf-8"))
        b = b[cut:]
    out.append(b.decode("utf-8"))
    return "\r\n ".join(out)


def hearings_ics(rows, cal_name):
    """An iCalendar file of upcoming meetings (times in UTC, so no VTIMEZONE needed).
    No end time is given: the sources rarely publish one, and we don't invent it."""
    from zoneinfo import ZoneInfo
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Govbot//Public Hearings//EN",
             "CALSCALE:GREGORIAN", "METHOD:PUBLISH", "X-WR-CALNAME:" + _ics_text(cal_name),
             "X-PUBLISHED-TTL:PT12H", "REFRESH-INTERVAL;VALUE=DURATION:PT12H"]
    for r in rows:
        iso = r.get("scheduled_iso")
        if not iso:
            continue
        stamp = (r.get("first_seen") or "1970-01-01T00:00:00Z").replace("-", "").replace(":", "")
        lines += ["BEGIN:VEVENT", f"UID:{r['id']}@govbot-public-hearings", f"DTSTAMP:{stamp}"]
        if "time not posted" in (r.get("scheduled_display") or ""):
            lines.append("DTSTART;VALUE=DATE:" + iso[:10].replace("-", ""))
        else:
            dt = datetime.fromisoformat(iso).replace(
                tzinfo=ZoneInfo(r.get("timezone") or "America/Chicago"))
            lines.append("DTSTART:" + dt.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
        bills = ", ".join(b["id"] for b in r.get("bills", []))
        desc = "\n".join(x for x in (r.get("title"), bills and "Bills: " + bills,
                                     r.get("details_url")) if x)
        lines += ["SUMMARY:" + _ics_text(r.get("committee") or r.get("title")),
                  "DESCRIPTION:" + _ics_text(desc)]
        if r.get("location"):
            lines.append("LOCATION:" + _ics_text(r["location"]))
        if r.get("details_url"):
            lines.append("URL:" + r["details_url"])
        if r.get("status") == "canceled":
            lines.append("STATUS:CANCELLED")
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return "\r\n".join(_ics_fold(x) for x in lines) + "\r\n"


# --------------------------------------------------------------------------- #
# The page's data, split by place (hearings-data/)
# --------------------------------------------------------------------------- #
# The page used to download every hearing (hearings.json) before drawing anything; in session that
# is thousands of rows. Now it downloads a small index (every place's dates and a few flags, enough
# for the map, counts and stats) and one place's file only when that place is opened. hearings.json
# is still written in full: Govbot's pages and anyone reusing the data read it.
PD_CANCELED, PD_OPEN, PD_NOTICE = 1, 2, 4


def place_data(doc):
    """hearings.json -> (index, {code: place file}). Pure. The index's `summary` gives each place's
    time zone and its hearings as [date, flags] (1 canceled, 2 open for comment, 4 a federal notice),
    plus a third item, its topics as indexes into the index's `topics`, when it has any."""
    by = {}
    for h in doc.get("hearings") or []:
        by.setdefault(h["jurisdiction"], []).append(h)
    summary = {}
    topics = [c[0] for c in compile_topics()]
    for h in doc.get("hearings") or []:       # a topic only Govbot's bill data names goes last
        topics += [t for t in h.get("topics") or [] if t not in topics]
    tix = {t: i for i, t in enumerate(topics)}
    for code, rows in by.items():
        summary[code] = {"tz": next((h["timezone"] for h in rows if h.get("timezone")), None),
                         "h": [[(h.get("scheduled_iso") or "")[:10],
                                (PD_CANCELED if h.get("status") == "canceled" else 0)
                                | (PD_OPEN if h.get("status") != "canceled" and h.get("witness_slip_url") else 0)
                                | (PD_NOTICE if h.get("category") else 0),
                                *([[tix[t] for t in h["topics"]]] if h.get("topics") else [])] for h in rows]}
    # Every place we read is listed (the map's chips and the guide list), with hearings or not.
    juris = list(doc.get("jurisdictions") or [])
    have = {j.get("code") for j in juris}
    juris += [{k: v for k, v in j.items() if k in ("code", "name", "participation", "portal_url", "full_list_url", "how_to",
                                                   "participate_url", "participate_label")}
              for c, j in JURISDICTIONS.items() if c not in have]
    index = {"generated_at": doc.get("generated_at"), "source": doc.get("source"),
             "jurisdictions": juris, "topics": topics, "summary": summary}
    files = {code: {"generated_at": doc.get("generated_at"), "jurisdiction": code, "hearings": rows}
             for code, rows in by.items()}
    return index, files


def write_place_data(doc, out_dir, federal=None):
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    index, files = place_data(doc)
    for old in out.glob("*.json"):              # a place with nothing left loses its file
        if old.stem not in ("index", "search", "search-federal") and old.stem not in files:
            old.unlink()
    dump = lambda o: json.dumps(o, ensure_ascii=False, separators=(",", ":")) + "\n"
    (out / "index.json").write_text(dump(index))
    for code, f in files.items():
        (out / f"{code}.json").write_text(dump(f))
    (out / "search.json").write_text(dump(search_index(doc)))
    # Every open federal comment period, for search (the page lists the soonest few): its own
    # file, loaded after search.json, so state and local results never wait on it.
    if federal is not None:
        rows = [r for r in search_index(doc, federal)["rows"] if r["p"] == "us"]
        (out / "search-federal.json").write_text(dump({"generated_at": doc.get("generated_at"), "rows": rows}))
    return len(files)


# --------------------------------------------------------------------------- #
# The search index (hearings-data/search.json)
# --------------------------------------------------------------------------- #
# Search reads this one small file, fetched only once someone uses a search box. One row per
# hearing with just what a result card shows, plus the words to match, folded the same way as
# site/assets/search.js folds a query (fold_words / fold): lower case, accents dropped, anything
# but a-z and 0-9 a space. Two word lists: `h` (place, committee, bill numbers: a match there
# ranks higher) and `t` (subject, bill titles, room). Each word once, in no order.
SEARCH_KINDS = {"us": "federal", "usa": "congress", "chi": "local", "cps": "local", "cta": "local",
                **{c: "local" for c in LEGISTAR}}
SEARCH_SUBJECT_MAX = 240
SEARCH_BILL_TITLE_MAX = 140
_FOLD_DROP = re.compile(r"[^a-z0-9]+")
_FOLD_DOTS = re.compile(r"\b(?:[A-Za-z]\.){2,}")       # U.S. -> US, H.B. -> HB


def fold(text):
    text = _FOLD_DOTS.sub(lambda m: m.group(0).replace(".", "") + " ", str(text or ""))
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    return _FOLD_DROP.sub(" ", text).strip()


def fold_words(*texts):
    """Every folded word of the texts, once; a word mixing letters and digits (hb1234) also
    gives its digits (1234), so a bare number finds its bill."""
    out = []
    for t in texts:
        for w in fold(t).split():
            out.append(w)
            if re.search(r"[a-z]", w) and re.search(r"\d", w):
                out += re.findall(r"\d+", w)
    return " ".join(dict.fromkeys(out))


def _search_when(h):
    """The card's date chip: "Tue Dec 9 · 10:00 AM CST" (the place's own wall-clock time, as
    published), "Tue Dec 9" with no time posted, "Comments due Tue Dec 9" for federal."""
    iso = h.get("scheduled_iso") or ""
    try:
        d = datetime.fromisoformat(iso)
    except ValueError:
        return h.get("scheduled_display") or ""
    day = f"{d:%a %b} {d.day}"
    if h.get("jurisdiction") == "us":
        return "Comments due " + day
    if len(iso) <= 10 or "time not posted" in (h.get("scheduled_display") or "") or not h.get("timezone"):
        return day
    from zoneinfo import ZoneInfo
    zone = d.replace(tzinfo=ZoneInfo(h["timezone"])).tzname() or ""
    zone = "" if zone[:1] in "+-" else " " + zone          # Guam's "ChST" reads; "+10" doesn't
    return f"{day} · {(d.hour + 11) % 12 + 1}:{d:%M} {'PM' if d.hour >= 12 else 'AM'}{zone}"


def _clip(text, n):
    text = re.sub(r"\s+", " ", text or "").strip()
    return text if len(text) <= n else text[:n - 1].rstrip(" ,;:") + "…"


def search_index(doc, federal=None):
    """hearings.json -> the search index. Pure. Rows keep the feed's order (the page sorts).
    A place's name, code and usual time zone are said once, in `places`: its words match every
    one of its rows, and a row names its time zone (`z`) only when it differs.
    `federal`: every open federal comment period (the page shows only the soonest few). Those
    the page doesn't list carry `f` (the result opens the Federal Register's page itself), and
    paperwork reviews carry `n` (ranked below rules and hearings)."""
    names = {j["code"]: j.get("name") or j["code"].upper() for j in doc.get("jurisdictions") or []}
    hearings = doc.get("hearings") or []
    on_page = {h["id"] for h in hearings}
    if federal is not None:
        hearings = [h for h in hearings if h["jurisdiction"] != "us"] + list(federal)
    by = {}
    for h in hearings:
        by.setdefault(h["jurisdiction"], []).append(h)
    places, rows = {}, []
    for code in sorted(by):
        zones = collections.Counter(h.get("timezone") for h in by[code] if h.get("timezone"))
        tz = zones.most_common(1)[0][0] if zones else None
        places[code] = {"n": names.get(code, code.upper()), "k": SEARCH_KINDS.get(code, "state"),
                        "h": fold_words(names.get(code, code), code)}
        if tz:
            places[code]["z"] = tz
    for h in hearings:
        code = h["jurisdiction"]
        bills = h.get("bills") or []
        btitle = lambda b: b.get("govbot_title") or b.get("title") or ""
        # A federal rule is listed as its own one "bill" (its document number); its title is the subject.
        shown = [[b["id"], "" if code == "us" else _clip(btitle(b), SEARCH_BILL_TITLE_MAX)] for b in bills]
        head = fold_words(h.get("committee"), *(b["id"] for b in bills),
                          *(re.sub(r"[^A-Za-z0-9]", "", b["id"]) for b in bills))
        known = set(head.split())
        text = " ".join(w for w in fold_words(h.get("title"), h.get("location"), *map(btitle, bills),
                                              *(t for b in bills for t in b.get("govbot_tags") or [])).split()
                        if w not in known)
        r = {"p": code, "i": h["id"], "d": h.get("scheduled_iso") or "", "w": _search_when(h),
             "c": h.get("committee") or "", "s": _clip(h.get("title"), SEARCH_SUBJECT_MAX),
             "l": h.get("location") or "", "b": shown, "h": head, "t": text}
        if h.get("timezone") and h["timezone"] != places[code].get("z"):
            r["z"] = h["timezone"]
        if h.get("status") == "canceled":
            r["x"] = 1
        elif h.get("witness_slip_url") or h.get("comment_deadline"):
            r["o"] = 1                       # open for comment (a federal rule, a sign-up form, a deadline)
        if h.get("comment_deadline"):
            r["k"] = h["comment_deadline"]
        link = h.get("details_url") or h.get("witness_slip_url")
        if link:
            r["u"] = link
        if code == "us" and h["id"] not in on_page and link:
            r["f"] = 1
        if h.get("category") == "paperwork":
            r["n"] = 1
        rows.append(r)
    return {"generated_at": doc.get("generated_at"), "places": places, "rows": rows}


def write_downloads(data_dir, out_dir, names, now):
    """site/downloads/: hearings-<code>.csv (every meeting on file, past included),
    hearings-all.csv, <code>.ics (upcoming), manifest.json. Returns the manifest."""
    out = Path(out_dir)
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    today = now.strftime("%Y-%m-%d")
    every, manifest = [], {"license": "CC BY 4.0 (credit Govbot Public Hearings)",
                           "places": []}
    for d in sorted(p for p in Path(data_dir).iterdir() if p.is_dir()):
        rows = []
        for f in d.glob("*.json"):
            try:
                rows.append(json.loads(f.read_text()))
            except (OSError, ValueError):
                pass
        if not rows:
            continue
        rows.sort(key=lambda r: (r.get("scheduled_iso") or "9999", r["id"]))
        code = d.name
        name = names.get(code, code.upper())
        upcoming = [r for r in rows if (r.get("scheduled_iso") or "")[:10] >= today]
        (out / f"hearings-{code}.csv").write_text(hearings_csv(rows, names), encoding="utf-8")
        (out / f"{code}.ics").write_text(hearings_ics(upcoming, f"{name} hearings · Govbot"),
                                         encoding="utf-8")
        every += rows
        manifest["places"].append({"code": code, "name": name, "meetings": len(rows),
                                   "upcoming": len(upcoming),
                                   "csv": f"hearings-{code}.csv", "ics": f"{code}.ics"})
    (out / "hearings-all.csv").write_text(hearings_csv(every, names), encoding="utf-8")
    manifest["meetings"] = len(every)
    (out / "manifest.json").write_text(_dump(manifest))
    return manifest


# --------------------------------------------------------------------------- #
# offline (snapshot) build — no network
# --------------------------------------------------------------------------- #
def build_from_fixtures(fixtures_dir):
    """Deterministic build straight from raw __snapshots__ fixtures."""
    d = Path(fixtures_dir)
    hearings = []
    il_files = [("il_house.json", "house"), ("il_active.json", "house"),
                ("il_senate.json", "senate")]
    for fname, chamber in il_files:
        p = d / fname
        if p.exists():
            hearings.extend(parse_il_hearings(p.read_text(), chamber))
    wa_path = d / "wa_meetings.xml"
    if wa_path.exists():
        for m in parse_wa_meetings(wa_path.read_text()):
            items_file = d / f"wa_items_{m['_agenda_id']}.xml"
            ids = parse_wa_items(items_file.read_text()) if items_file.exists() else []
            hearings.append(wa_attach_bills(m, ids))
    # Massachusetts: a list stub file names the detail fixtures to parse.
    ma_list = d / "ma_hearings.json"
    if ma_list.exists():
        for eid in parse_ma_hearing_list(ma_list.read_text()):
            detail = d / f"ma_hearing_{eid}.json"
            if detail.exists():
                rec = parse_ma_hearing(detail.read_text())
                if rec:
                    hearings.append(rec)
    # Alaska: one BASIS meetings document.
    ak_path = d / "ak_meetings.json"
    if ak_path.exists():
        hearings.extend(parse_ak_meetings(ak_path.read_text()))
    # Chicago: one real eLMS /meeting-agenda response.
    chi_path = d / "chi_meetings.json"
    if chi_path.exists():
        hearings.extend(parse_chi_meetings(chi_path.read_text()))
    # Federal: a trimmed real Federal Register response (deterministic).
    fr_path = d / "fr_documents.json"
    if fr_path.exists():
        hearings.extend(parse_fr_documents(fr_path.read_text()))
    return hearings


# --------------------------------------------------------------------------- #
# assembly
# --------------------------------------------------------------------------- #
def assemble(hearings, jurisdictions, source, now):
    # Only upcoming hearings: drop anything whose date is before today. A hearing
    # with an unparseable time (scheduled_iso None) is kept — we can't prove it's
    # past. "Today" uses the build date so a hearing earlier today still shows.
    today = now.strftime("%Y-%m-%d")
    hearings = [h for h in hearings
                if not h.get("scheduled_iso") or h["scheduled_iso"][:10] >= today]
    # Federal: only the soonest-closing share is kept; the rest is one click away
    # (open_total + full_list_url ride on the federal jurisdiction entry).
    extra = {}
    fed = [h for h in hearings if h["jurisdiction"] == "us"]
    if fed:
        shown, extra["us"] = federal_preview(fed, now.date())
        hearings = [h for h in hearings if h["jurisdiction"] != "us"] + shown
    # USA (Federal) leads, then the rest alphabetically — the dashboard shows the
    # federal comment periods above the state hearings.
    rank = lambda code: ({"us": 0, "usa": 1}.get(code, 2), code)
    used = [j for j in jurisdictions if any(h["jurisdiction"] == j for h in hearings)] \
        or list(jurisdictions)
    used = sorted(used, key=rank)
    hearings = sorted(hearings, key=lambda h: (
        rank(h["jurisdiction"]), h["scheduled_iso"] or "9999", h["id"]))
    counts = {}
    for h in hearings:
        counts[h["jurisdiction"]] = counts.get(h["jurisdiction"], 0) + 1
    return {
        "generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": source,
        "jurisdictions": [
            {**{k: v for k, v in JURISDICTIONS[j].items()
                if k in ("code", "name", "participation", "portal_url", "full_list_url", "how_to",
                         "last_confirmed", "participate_url", "participate_label")},
             **extra.get(j, {})}
            for j in used if j in JURISDICTIONS
        ],
        "counts": counts,
        "hearings": hearings,
    }


# --------------------------------------------------------------------------- #
# RSS feed
# --------------------------------------------------------------------------- #
# Public URL where the dashboard (and this feed) live, so readers resolve links.
SITE_URL = "https://publichearings.getgovbot.org/"
FEED_URL = SITE_URL + "hearings.xml"

# Attaching this XSLT makes a browser render the feed as a readable page instead
# of a raw "this XML has no style information" tree (feed readers ignore it and
# parse the RSS as usual). The stylesheet lives at dashboard/feed.xsl, so the
# whole-calendar feed at the dashboard root references "feed.xsl" and a granular
# feed one directory down references "../feed.xsl". See site/feed.xsl.
FEED_XSL = "feed.xsl"


def _xml_prolog(xsl_href):
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<?xml-stylesheet type="text/xsl" href="{xsl_href}"?>\n')


def _pretty_when(h):
    """Human 'Aug 4, 2026, 10:00 AM' from scheduled_iso, else the raw display."""
    s = h.get("scheduled_iso") or ""
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})", s)
    if not m:
        return h.get("scheduled_display") or "Time TBA"
    months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep",
              "Oct", "Nov", "Dec"]
    hh = int(m.group(4))
    ampm = "PM" if hh >= 12 else "AM"
    hh = (hh + 11) % 12 + 1
    return (f"{months[int(m.group(2)) - 1]} {int(m.group(3))}, {m.group(1)}, "
            f"{hh}:{m.group(5)} {ampm}")


# Feed dates are published in Central time (CST/CDT) to match the govbot
# dashboard's home turf; zoneinfo is DST-aware, with a UTC fallback if the IANA
# database is unavailable (still a valid RFC-822 date, just not localized).
try:
    from zoneinfo import ZoneInfo
    FEED_TZ = ZoneInfo("America/Chicago")
except Exception:  # pragma: no cover - tzdata unavailable
    FEED_TZ = timezone.utc


def _feed_prelude(doc):
    """Shared (built_822, names) derived from a hearings doc for feed rendering.
    built_822 is expressed in Central time."""
    from email.utils import format_datetime
    built = datetime.strptime(doc["generated_at"], "%Y-%m-%dT%H:%M:%SZ").replace(
        tzinfo=timezone.utc)
    names = {j["code"]: j["name"] for j in doc.get("jurisdictions", [])}
    return format_datetime(built.astimezone(FEED_TZ)), names


def _esc(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def _add_item(ch, h, state, built_822):
    """Append one <item> for hearing `h` to channel `ch`.

    The title leads with what the hearing is about (its subject, or the
    committee) and when; the description is a few labelled lines of HTML
    (readers and the browser stylesheet render it) so a reader shows the
    place, the bills with their titles and the way to take part without
    opening anything."""
    canceled = h.get("status") == "canceled"
    status = " [CANCELED]" if canceled else ""
    committee = h.get("committee") or "Committee"
    subject = (h.get("title") or "").strip()
    # ILGA titles read "SUBJECT MATTER:  HB 1643"; the bills line already says so.
    if re.match(r"(?i)subject matter:", subject):
        subject = ""
    what = subject if subject and subject.lower() != committee.lower() else committee
    # Widgets that embed a feed show only the title, so it says it all on one
    # line: the state, what and who, when, and (state hearings) the bills.
    bill_ids = [b["id"] for b in h.get("bills", [])]
    who = f" ({committee})" if what != committee else ""
    on = f" · {', '.join(bill_ids)}" if bill_ids and h.get("jurisdiction") != "us" else ""
    when = _pretty_when(h)
    # A federal date is a comment deadline, not a meeting time.
    if h.get("jurisdiction") == "us":
        m = re.match(r"(\d{4})-(\d{2})-(\d{2})", h.get("scheduled_iso") or "")
        if m:
            months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep",
                      "Oct", "Nov", "Dec"]
            when = f"Comments due {months[int(m.group(2)) - 1]} {int(m.group(3))}, {m.group(1)}"
    # A meeting with its own written-comment deadline (Chicago's) says that first: it comes first.
    due = _pretty_when({"scheduled_iso": h["comment_deadline"]}) if h.get("comment_deadline") else ""
    if due and not canceled:
        when = f"Comments due {due}; hearing {when}"
    title = f"{state} · {what}{who} — {when}{status}{on}"

    lines = []
    if canceled:
        lines.append("<b>Canceled.</b>")
    if subject and what != committee:
        lines.append(f"<b>Committee:</b> {_esc(committee)}")
    lines.append(f"<b>Where:</b> {_esc(state)}")
    lines.append(f"<b>When:</b> {_esc(when)}")
    if h.get("location"):
        lines.append(f"<b>Place:</b> {_esc(h['location'])}")
    bills = h.get("bills", [])
    if bills:
        parts = []
        for b in bills:
            label = _esc(b["id"])
            if b.get("title") and b["title"] != h.get("title"):
                label += f" — {_esc(b['title'])}"
            parts.append(f'<a href="{_esc(b["url"])}">{label}</a>' if b.get("url") else label)
        lines.append(f"<b>Bill{'s' if len(bills) > 1 else ''}:</b> " + "; ".join(parts))
    if not canceled and h.get("witness_slip_url"):
        u = _esc(h["witness_slip_url"])
        lines.append(f'<b>Take part:</b> <a href="{u}">{u}</a>')
    if h.get("details_url"):
        u = _esc(h["details_url"])
        lines.append(f'<b>Details:</b> <a href="{u}">{u}</a>')

    item = ET.SubElement(ch, "item")
    ET.SubElement(item, "title").text = title
    ET.SubElement(item, "link").text = h.get("details_url") or SITE_URL
    ET.SubElement(item, "description").text = "<br/>".join(lines)
    ET.SubElement(item, "category").text = state
    ET.SubElement(item, "guid", {"isPermaLink": "false"}).text = h["id"]
    ET.SubElement(item, "pubDate").text = built_822


def _feed_xml(title, description, self_url, hearings, names, built_822,
              xsl_href="../" + FEED_XSL):
    """Render an RSS 2.0 channel (one <item> per hearing) as a string."""
    rss = ET.Element("rss", {"version": "2.0",
                             "xmlns:atom": "http://www.w3.org/2005/Atom"})
    ch = ET.SubElement(rss, "channel")
    ET.SubElement(ch, "title").text = title
    ET.SubElement(ch, "link").text = SITE_URL
    ET.SubElement(ch, "description").text = description
    ET.SubElement(ch, "language").text = "en-us"
    ET.SubElement(ch, "lastBuildDate").text = built_822
    ET.SubElement(ch, "atom:link", {"href": self_url, "rel": "self",
                                    "type": "application/rss+xml"})
    for h in hearings:
        state = names.get(h["jurisdiction"], h["jurisdiction"].upper())
        _add_item(ch, h, state, built_822)
    return _xml_prolog(xsl_href) + ET.tostring(rss, encoding="unicode") + "\n"


def to_rss(doc):
    """Render the whole hearings document as an RSS 2.0 feed (one item per
    hearing). Pure/deterministic given `doc`. Feed readers subscribe to this to
    get every upcoming committee hearing without visiting the dashboard.
    """
    built_822, names = _feed_prelude(doc)
    return _feed_xml(
        "govbot — Upcoming committee hearings & witness slips",
        "Upcoming legislative committee hearings where the public can weigh in "
        "(Illinois, Washington, Massachusetts, Alaska + federal rules), refreshed every 12 hours by Govbot.",
        FEED_URL, doc.get("hearings", []), names, built_822, xsl_href=FEED_XSL)


def bill_feed_name(jurisdiction, bill_id):
    """Deterministic per-bill feed filename, e.g. ('il', 'HB 1643') -> 'il-HB1643.xml'.
    The hearings page recomputes this exact name to link each bill to its feed,
    so both sides must normalize identically (see _norm_bill_id)."""
    return f"{jurisdiction}-{_norm_bill_id(bill_id)}.xml"


def bill_feeds(doc):
    """One RSS feed per distinct bill that appears in any hearing.

    Returns {filename: xml_string}. Each feed lists just the hearings that
    reference that bill, so a reader can follow a single bill instead of the
    whole calendar. Pure/deterministic given `doc`.
    """
    built_822, names = _feed_prelude(doc)
    # Group hearings by (jurisdiction, normalized id); keep the first display id
    # seen so the human-facing title reads naturally.
    groups = {}
    for h in doc.get("hearings", []):
        for b in h.get("bills", []):
            key = (h["jurisdiction"], _norm_bill_id(b["id"]))
            g = groups.get(key)
            if g is None:
                g = groups[key] = {"jur": h["jurisdiction"], "id": b["id"], "hearings": []}
            g["hearings"].append(h)

    feeds = {}
    for g in groups.values():
        state = names.get(g["jur"], g["jur"].upper())
        disp = g["id"]
        fname = bill_feed_name(g["jur"], disp)
        self_url = SITE_URL + "hearings/" + fname
        feeds[fname] = _feed_xml(
            f"govbot — {state} {disp}: upcoming committee hearings",
            f"Upcoming committee hearings featuring {state} {disp}, "
            f"refreshed every 12 hours by Govbot.",
            self_url, g["hearings"], names, built_822)
    return feeds


def jurisdiction_feed_name(code):
    """Per-state feed filename, e.g. 'wa' -> 'wa.xml'. No hyphen, so it never
    collides with a per-bill '<jur>-<ID>.xml' or a per-hearing 'hearing-*.xml'."""
    return f"{code}.xml"


def jurisdiction_feeds(doc):
    """One RSS feed per jurisdiction (all of that state's upcoming hearings), so
    a state whose hearings list no individual bills (e.g. WA committee meetings)
    is still followable. Returns {filename: xml_string}."""
    built_822, names = _feed_prelude(doc)
    by_code = {}
    for h in doc.get("hearings", []):
        by_code.setdefault(h["jurisdiction"], []).append(h)
    feeds = {}
    for code, hearings in by_code.items():
        state = names.get(code, code.upper())
        fname = jurisdiction_feed_name(code)
        feeds[fname] = _feed_xml(
            f"govbot — {state}: upcoming committee hearings",
            f"All upcoming {state} legislative committee hearings, "
            f"refreshed every 12 hours by Govbot.",
            SITE_URL + "hearings/" + fname, hearings, names, built_822)
    return feeds


def hearing_feed_name(hearing_id):
    """Per-hearing feed filename, e.g. 'wa-other-33551' -> 'hearing-wa-other-33551.xml'.
    The 'hearing-' prefix keeps it distinct from per-bill/per-state names; other
    characters are sanitized to stay filesystem/URL safe."""
    safe = re.sub(r"[^A-Za-z0-9._-]", "-", hearing_id or "")
    return f"hearing-{safe}.xml"


def hearing_feeds(doc):
    """One RSS feed per individual hearing (a single item that updates if the
    hearing is rescheduled or canceled), so any committee meeting is followable
    on its own. Returns {filename: xml_string}."""
    built_822, names = _feed_prelude(doc)
    feeds = {}
    for h in doc.get("hearings", []):
        state = names.get(h["jurisdiction"], h["jurisdiction"].upper())
        fname = hearing_feed_name(h["id"])
        feeds[fname] = _feed_xml(
            f"govbot — {state} {h.get('committee', 'committee')}: {_pretty_when(h)}",
            f"A single {state} committee hearing tracked by govbot; the item "
            f"updates if it is rescheduled or canceled.",
            SITE_URL + "hearings/" + fname, [h], names, built_822)
    return feeds


def participation_feeds(doc, participation_path):
    """An empty-but-valid per-jurisdiction feed for every participation-directory
    state that has no live feed yet, so a reader can subscribe to their state
    now and get items the moment it starts posting hearings. Never overwrites a
    populated jurisdiction feed. Fail-soft: a missing/bad participation file
    contributes nothing. Returns {filename: xml_string}."""
    try:
        data = json.loads(Path(participation_path).read_text())
    except (OSError, json.JSONDecodeError):
        return {}
    built_822, names = _feed_prelude(doc)
    have = {h["jurisdiction"] for h in doc.get("hearings", [])}
    feeds = {}
    for j in data.get("jurisdictions", []):
        code = j.get("code")
        if not code or code in have:
            continue  # populated feed already produced by jurisdiction_feeds
        state = j.get("name", code.upper())
        fname = jurisdiction_feed_name(code)
        feeds[fname] = _feed_xml(
            f"govbot — {state}: upcoming committee hearings",
            f"Upcoming {state} legislative committee hearings. No hearings are "
            f"in govbot's window yet; subscribe now to get them when {state} "
            f"starts posting. Refreshed every 12 hours.",
            SITE_URL + "hearings/" + fname, [], names, built_822)
    return feeds


def all_feeds(doc, participation_path=None):
    """Every per-entity feed to publish alongside the whole-calendar hearings.xml:
    one per bill, one per jurisdiction, one per hearing, and (when a participation
    directory is given) an empty placeholder feed for every not-yet-live state."""
    feeds = {}
    feeds.update(bill_feeds(doc))
    feeds.update(jurisdiction_feeds(doc))
    feeds.update(hearing_feeds(doc))
    if participation_path:
        # Placeholders first so a real populated jurisdiction feed always wins.
        placeholders = participation_feeds(doc, participation_path)
        placeholders.update(feeds)
        feeds = placeholders
    return feeds


# --------------------------------------------------------------------------- #
# govbot bill enrichment
# --------------------------------------------------------------------------- #
def _norm_bill_id(s):
    return re.sub(r"[^A-Z0-9]", "", (s or "").upper())


# --------------------------------------------------------------------------- #
# Topics (for the page's topic filter)
# --------------------------------------------------------------------------- #
# Each hearing gets Govbot's topics: its bills' own Govbot topics, plus Govbot's keyword topics
# (scraper/topics.json, a copy of Govbot's scripts/dashboard_tags.json) found in its committee
# name, subject and bill titles. Whole words, the same rule as Govbot's keyword tagger.
TOPICS_FILE = Path(__file__).with_name("topics.json")


def _kw(k):
    """A keyword as a whole word, also with a plural or -ness ending (homeless -> homelessness)."""
    return re.compile(r"\b" + re.escape(k.lower()).replace(r"\ ", r"\s+") + r"(?:s|es|ness)?\b")


def compile_topics(path=TOPICS_FILE):
    """[(topic, include patterns, committee-name patterns)]."""
    try:
        raw = json.loads(Path(path).read_text())
    except (OSError, json.JSONDecodeError):
        return []
    # Policy topics (Govbot's) first, then what kind of meeting it is (this site's), each a whole-word match.
    out = [(name, [_kw(k) for k in t.get("include_keywords") or []], [_kw(k) for k in t.get("committee_keywords") or []])
           for name, t in (raw.get("topics") or {}).items()]
    return out + [(name, [_kw(k) for k in words], []) for name, words in (raw.get("hearing_topics") or {}).items()]


def hearing_topics(h, compiled):
    """A hearing's topics, in topics.json's order. Pure."""
    bills = h.get("bills") or []
    found = {t for b in bills for t in b.get("govbot_tags") or []}
    committee = (h.get("committee") or "").lower()
    text = " ".join([committee, h.get("title") or "",
                     *(b.get("govbot_title") or b.get("title") or "" for b in bills)]).lower()
    order = [c[0] for c in compiled]
    for name, pats, cpats in compiled:
        if name not in found and (any(p.search(text) for p in pats) or any(p.search(committee) for p in cpats)):
            found.add(name)
    if committee.strip() in ("senate", "house", "assembly", "legislative day") and "floor sessions" in order:
        found.add("floor sessions")              # a chamber's own day on the floor, listed under its bare name
        found.discard("capitol events")          # ("<group>'s Legislative Day" is a visitors' event; the bare name isn't)
    return sorted(found, key=lambda t: (order.index(t) if t in order else len(order), t))


def add_topics(hearings, compiled=None):
    compiled = compile_topics() if compiled is None else compiled
    n = 0
    for h in hearings:
        t = hearing_topics(h, compiled)
        if t:
            h["topics"] = t
            n += 1
        else:
            h.pop("topics", None)
    return n


# --------------------------------------------------------------------------- #
# Each meeting's own page, where a place's site has one the meeting scrapers don't pass on
# --------------------------------------------------------------------------- #
# Some places' meetings (from Open States' scrapers) reach us with only their schedule page as source,
# though the site gives every meeting its own page or agenda (Dec 2026, per request: "every hearing
# links its own"). For those, read the site's own data and match each meeting by its local start time
# and name. Alabama: the Legislature's meeting list (the GraphQL its schedule page loads) → /schedule/<id>.
# South Dakota: its Documents/Schedule list → the meeting's agenda page, once it's published.
# Guam: the Legislature's public Google Calendar → the session's agenda PDF, else the event's own page.
AL_GRAPHQL = "https://alaleg.gov/graphql"
AL_MEETING = "https://alaleg.gov/schedule/{}"
SD_SCHEDULE = "https://sdlegislature.gov/api/Documents/Schedule"
SD_AGENDA = "https://sdlegislature.gov/api/Documents/{}.html"
GU_ICS = "https://calendar.google.com/calendar/ical/webmaster%40guamlegislature.com/public/basic.ics"


def _local(iso_utc, tz):
    from zoneinfo import ZoneInfo
    try:
        dt = datetime.fromisoformat(iso_utc.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return ""
    return dt.astimezone(ZoneInfo(tz)).strftime("%Y-%m-%dT%H:%M:%S")


def _same_name(a, b):
    """Two spellings of one meeting's name: one holds the other, or they share their first two words."""
    fa, fb = fold(a), fold(b)
    if not fa or not fb:
        return False
    return fa in fb or fb in fa or fa.split()[:2] == fb.split()[:2]


def parse_al_meetings(json_text):
    """Alabama's meeting list -> [(local start, name, its own page)]. Pure."""
    try:
        rows = json.loads(json_text or "{}")["data"]["meetings"]["data"] or []
    except (ValueError, KeyError, TypeError):
        return []
    return [(_local(r.get("startDate"), "America/Chicago"), r.get("title") or r.get("committeeName") or "",
             r.get("agendaUrl") or AL_MEETING.format(r["id"])) for r in rows if r.get("id")]


def parse_sd_schedule(json_text):
    """South Dakota's schedule -> [(local start, committee, agenda page)], meetings only. Pure."""
    try:
        rows = json.loads(json_text or "{}").get("sessionMeetings") or []
    except (ValueError, AttributeError):
        return []
    out = []
    for r in rows:
        if r.get("NoMeeting") or not r.get("DocumentId"):
            continue
        name = (r.get("InterimYearCommitteeName") or r.get("CommitteeFullName")
                or re.split(r"\s+Agenda\b", r.get("Title") or "")[0])
        out.append(((r.get("DocumentDate") or "")[:19], name, SD_AGENDA.format(r["DocumentId"])))
    return out


def parse_gu_calendar(ics_text):
    """Guam's public calendar -> [(local start, summary, link)]: the event's attached PDF (its agenda), else
    the event's own page on the calendar. Pure."""
    text = re.sub(r"\r?\n[ \t]", "", ics_text or "")
    out = []
    for ev in re.findall(r"BEGIN:VEVENT(.*?)END:VEVENT", text, re.S):
        f = lambda k: (re.search(rf"^{k}[^:\n]*:(.*)$", ev, re.M) or [None, ""])[1].strip()
        start, uid = f("DTSTART"), f("UID").replace("@google.com", "")
        m = re.fullmatch(r"(\d{4})(\d\d)(\d\d)T(\d\d)(\d\d)(\d\d)Z", start)
        if not m or not uid:
            continue
        local = _local("{}-{}-{}T{}:{}:{}Z".format(*m.groups()), "Pacific/Guam")
        attach = re.search(r"^ATTACH[^:\n]*FMTTYPE=application/pdf[^:\n]*:(https://\S+)", ev, re.M)
        eid = base64.b64encode(f"{uid} webmaster@guamlegislature.com".encode()).decode().rstrip("=")
        out.append((local, f("SUMMARY").replace("\\,", ","),
                    attach.group(1) if attach else f"https://calendar.google.com/calendar/event?eid={eid}"))
    return out


def match_own_links(hearings, code, meetings):
    """Give each of a place's meetings with only a calendar link its own page from meetings
    [(local start, name, link)]: same start time, matching name. Returns how many got one. Pure."""
    n = 0
    for h in hearings:
        if h.get("jurisdiction") != code or h.get("details_url") or not h.get("scheduled_iso"):
            continue
        for when, name, link in meetings:
            if when == h["scheduled_iso"] and _same_name(h.get("committee") or h.get("title") or "", name):
                h["details_url"] = link
                h.pop("calendar_url", None)
                n += 1
                break
    return n


_CHAMBER_ONLY = re.compile(r"^(the )?(senate|house|house of representatives|assembly|legislature)$", re.I)


def drop_empty_and_repeats(hearings):
    """Leave out (1) a meeting listed twice: the same place, name and start, and links and subjects that don't
    disagree (Iowa lists a joint meeting on both chambers' pages; New Hampshire's repeats share one event page),
    keeping the one with its own link (two different meetings at one time, like Chicago's public hearing and
    its committee meeting, each have their own page and stay); (2) an entry that is only a chamber's name, with
    no subject and no page of its own (Minnesota's "Senate" on days the Senate offices are closed; a floor day
    listed with nothing to open); (3) Arizona's Capitol events (advocacy days, receptions, races: the Legislature
    lists them with no page of their own, and they aren't hearings; its committee meetings always come with their
    own agenda, so an Arizona entry with no link of its own is one of those; per request, Dec 2026).
    Returns the kept list, in order. Pure."""
    out, seen = [], {}
    for h in hearings:
        if h.get("jurisdiction") == "az" and not h.get("details_url") and not h.get("witness_slip_url"):
            continue
        if (_CHAMBER_ONLY.match((h.get("committee") or "").strip()) and not (h.get("title") or "").strip()
                and not h.get("details_url") and not h.get("witness_slip_url")):
            continue
        key = (h.get("jurisdiction"), fold(h.get("committee") or ""), h.get("scheduled_iso"))
        if key[2] and h.get("jurisdiction") != "us":     # federal rows are each their own
            same = lambda a, b: not a or not b or a == b
            twin = next((k for k in seen.get(key, []) if same(k.get("details_url"), h.get("details_url"))
                         and same(fold(k.get("title") or ""), fold(h.get("title") or ""))), None)
            if twin is not None:
                if h.get("details_url") and not twin.get("details_url"):
                    out[out.index(twin)] = h
                    seen[key][seen[key].index(twin)] = h
                continue
            seen.setdefault(key, []).append(h)
        out.append(h)
    return out


def add_own_links(hearings):
    """The fetching side of match_own_links, for the places it covers. Fail-soft per place."""
    n = 0
    codes = {h.get("jurisdiction") for h in hearings if not h.get("details_url") and h.get("calendar_url")}
    if "al" in codes:
        body = json.dumps({"query": "query m($d: DateTime){ meetings(where:{startDate:{gte:$d}}){data{id startDate title "
                                    "committeeName agendaUrl}}}",
                           "variables": {"d": datetime.now(timezone.utc).strftime("%Y-%m-%dT00:00:00Z")}}).encode()
        try:
            req = urllib.request.Request(AL_GRAPHQL, data=body, headers={
                "User-Agent": UA, "Content-Type": "application/json", "Origin": "https://alaleg.gov",
                "Referer": "https://alaleg.gov/", "X-Requested-With": "XMLHttpRequest"})
            with _open(req, FETCH_TIMEOUT) as r:
                n += match_own_links(hearings, "al", parse_al_meetings(r.read().decode("utf-8", "replace")))
        except Exception as e:                       # fail-soft: the meeting keeps its calendar link
            print(f"warning: Alabama meetings: {e}", file=sys.stderr)
    if "sd" in codes:
        # Only agendas already published (the schedule lists them ahead; the page is a 404 until then).
        listed = [m for m in parse_sd_schedule(fetch_text(SD_SCHEDULE) or "") if fetch_text(m[2])]
        n += match_own_links(hearings, "sd", listed)
    if "gu" in codes:
        n += match_own_links(hearings, "gu", parse_gu_calendar(fetch_text(GU_ICS) or ""))
    return n


def enrich_from_govbot(hearings, data_path):
    """Cross-reference each hearing's bills against govbot's own bill dataset
    (its per-state bills/<code>.json files, merged into one data.json) and attach the govbot title + topic tags where
    the bill is tracked. IL and WA are both scraped by govbot, so their hearing
    bills resolve to real govbot records. Fail-soft: a missing/partial data.json
    (e.g. the offline sample) simply means no enrichment."""
    try:
        data = json.loads(Path(data_path).read_text())
    except (OSError, json.JSONDecodeError):
        return 0
    index = {}
    for b in data.get("bills", []):
        st = (b.get("state") or "").lower()
        index[(st, _norm_bill_id(b.get("id")))] = b
    matched = 0
    for h in hearings:
        for bill in h.get("bills", []):
            rec = index.get((h["jurisdiction"], _norm_bill_id(bill["id"])))
            if not rec:
                continue
            title = (rec.get("title") or "").strip()
            if title:
                bill["govbot_title"] = title
            tags = [t for t in (rec.get("tags") or []) if t]
            if tags:
                bill["govbot_tags"] = tags
            # A bill with no link of its own gets its official page from the Govbot record
            # (each record's url is the legislature's own bill page).
            if not bill.get("url") and (rec.get("url") or "").startswith(("https://", "http://")):
                bill["url"] = rec["url"]
            if title or tags:
                matched += 1
    return matched


# --------------------------------------------------------------------------- #
# Place pages: one short, plain-HTML answer page per place (AEO / GEO)
# --------------------------------------------------------------------------- #
# The map is drawn by JavaScript, which most search and AI crawlers don't run. So every
# refresh also writes site/places/<slug>.html: one focused page per place that opens with
# the answer ("To weigh in at a Virginia legislative hearing, ..."), then numbered steps,
# the upcoming hearings, a short FAQ, and schema.org labels (FAQPage, HowTo, Event,
# BreadcrumbList) saying what each part is. Plus site/sitemap.xml. All outside text is
# escaped (html.escape; JSON-LD with "<" escaped so it can't close the script tag).
ACTION = {
    "witness_slip": "file an online witness slip before the hearing starts",
    "committee_sign_in": "sign in online for that committee meeting to testify or record your position",
    "written_testimony": "send written testimony to the committee before the hearing",
    "public_comment": "send a public comment through the official form before the deadline",
    "request_to_speak": "register through the legislature's Request to Speak system",
    "appearance_form": "fill out the committee's appearance form",
    "position_letter": "send a position letter to the committee",
    "contact_only": "testify in person or write to the committee chair before the hearing",
}
STEP = {
    "witness_slip": "Fill in the slip: who you are, your position (for, against or no position) and whether you want to testify. It closes when the hearing starts, and it is public.",
    "committee_sign_in": "Sign in for that meeting and choose whether to testify or only note your position.",
    "written_testimony": "Write your testimony, name the bill number, and send it to the committee before the hearing.",
    "public_comment": "Write your comment, name the bill or topic, and send it through the official form before the deadline.",
    "request_to_speak": "Find the agenda item, then record your position or ask to speak.",
    "appearance_form": "Fill out the appearance form to speak or to put your position on the record.",
    "position_letter": "Write a short letter naming the bill number and your position, and send it to the committee.",
    "contact_only": "Email the committee chair before the hearing, or go to the hearing and testify in person.",
}
SLUG = {"us": "federal", "usa": "congress", "chi": "chicago"}
# Local governments' own way in, said first on their place pages.
LOCAL_ACTION = {
    "chi": "send a written comment by the deadline in the meeting's notice",
    "cook": "register with the Board Secretary at least 24 hours before the meeting, or email a written comment",
    "cle": "register to speak between noon the Wednesday before and 2 p.m. on the meeting day",
    "cps": "register to speak during the meeting's 24-hour sign-up window, or send a written comment",
    "cta": "send the speaker request form to the Board Office before the meeting",
    "cpd": "register to speak between noon the Friday before and noon Monday, or write to the Board",
}
PAGES_MAX = 40          # hearings listed (and labelled as Events) per place page


def place_slug(code, name):
    return SLUG.get(code) or re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def _jsonld(obj):
    return json.dumps(obj, ensure_ascii=False, indent=1).replace("<", "\\u003c")


def _human_time(h):
    iso = h.get("scheduled_iso") or ""
    m = re.match(r"(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d)", iso)
    if not m:
        return h.get("scheduled_display") or "Time to be announced"
    y, mo, d, hh, mm = (int(x) for x in m.groups())
    day = f"{_MONTHS[mo - 1]} {d}, {y}"
    if "time not posted" in (h.get("scheduled_display") or ""):
        return day
    return f"{day}, {(hh + 11) % 12 + 1}:{mm:02d} {'PM' if hh >= 12 else 'AM'}"


def _event_ld(h, name):
    from zoneinfo import ZoneInfo
    iso = h.get("scheduled_iso")
    start = iso[:10]
    if iso and "time not posted" not in (h.get("scheduled_display") or ""):
        try:
            start = datetime.fromisoformat(iso).replace(
                tzinfo=ZoneInfo(h.get("timezone") or "America/Chicago")).isoformat()
        except (ValueError, KeyError):
            pass
    ev = {"@type": "Event", "name": h.get("committee") or h.get("title") or "Public hearing",
          "startDate": start, "isAccessibleForFree": True,
          "eventStatus": "https://schema.org/Event" + ("Cancelled" if h.get("status") == "canceled" else "Scheduled"),
          "organizer": {"@type": "GovernmentOrganization", "name": name}}
    if h.get("title"):
        ev["description"] = h["title"][:300]
    if h.get("location"):
        ev["location"] = {"@type": "Place", "name": h["location"], "address": h["location"]}
    if h.get("details_url"):
        ev["url"] = h["details_url"]
    return ev


PART_LABEL = {"witness_slip": "File a witness slip", "committee_sign_in": "Sign in to testify",
              "written_testimony": "Submit written testimony", "public_comment": "Submit a public comment",
              "request_to_speak": "Request to speak", "appearance_form": "Fill out an appearance form",
              "position_letter": "Send a position letter"}


def a_an(name):
    """'an Illinois', 'an Ohio', 'a Utah', 'a U.S. ...': by the first sound, which for these
    place names is the first letter (U sounds like "you")."""
    return "an" if name[:1].upper() in "AEIO" else "a"


def place_page(p, hearings, generated_at, has_downloads, tips=()):
    """One place's page as HTML (pure). p: {code, name, participation, portal_url, how_to}."""
    import html as H
    e = lambda s: H.escape(s or "", quote=True)
    code, name = p["code"], p["name"]
    slug = place_slug(code, name)
    url = SITE_URL + f"places/{slug}.html"
    kind = p.get("participation") or "contact_only"
    up = [h for h in hearings if h["jurisdiction"] == code and h.get("status") != "canceled"]
    shown = up[:PAGES_MAX]
    asof = generated_at[:10]
    if code == "usa":
        q1 = "How do I weigh in on a congressional hearing?"
        lead = ("To weigh in on a congressional hearing, contact your representative and senators "
                "before it, or send a written statement for the hearing record where the committee "
                "accepts one. Witnesses who testify are invited by the committee.")
        steps = ["Find the hearing or markup for the bill or topic you care about (upcoming ones are listed below).",
                 "Find your representative and senators: https://www.congress.gov/members/find-your-member",
                 "Call, email or write to them before the hearing, naming the bill number and your position.",
                 "If the committee accepts statements from the public for the record, send yours by its deadline (each committee's site says how)."]
        title = "How to weigh in on a congressional hearing · Govbot Public Hearings"
        h1 = "How to weigh in on a congressional hearing"
        what = "hearings"
    elif code == "us":
        q1 = "How do I comment on a federal rule?"
        lead = ("To comment on a federal rule, open it on Regulations.gov and submit your comment "
                "before its comment deadline. Comments are public and the agency must consider them.")
        steps = ["Find a proposed rule open for comment (the soonest-closing are listed below).",
                 "Open it on Regulations.gov and choose Comment.",
                 "Say what you support or oppose and why, with facts from your own experience, then submit before the deadline."]
        title = "How to comment on a federal rule · Govbot Public Hearings"
        h1 = "How to comment on a federal rule"
        what = "comment periods"
    else:
        local = code in LOCAL_ACTION
        body = "meeting" if local else "legislative hearing"
        q1 = f"How do I take part in {a_an(name)} {name} {body}?"
        action = LOCAL_ACTION.get(code) or ACTION.get(kind, ACTION["contact_only"])
        lead = f"To weigh in at {a_an(name)} {name} {body}, {action}."
        where = (f"Open {name}'s official form for taking part: {p['participate_url']}" if p.get("participate_url")
                 else f"Follow the meeting notice; {name}'s official meetings calendar is {p.get('portal_url')}" if local
                 else f"Follow the hearing notice; {name}'s official legislature site is {p.get('portal_url')}")
        steps = [f"Find the hearing for the bill or topic you care about (upcoming {name} hearings are listed below).",
                 where,
                 STEP.get(kind, STEP["contact_only"]),
                 "Check the hearing notice for its exact rules and deadline."]
        title = f"How to testify at {a_an(name)} {name} hearing · Govbot Public Hearings"
        h1 = f"How to take part in {a_an(name)} {name} {body}"
        what = "hearings"
    if up:
        first = up[0]
        q2a = (f"{len(up)} {what} are posted for the next few weeks. The soonest is "
               f"{first.get('committee') or first.get('title')} on {_human_time(first)}.")
    else:
        q2a = (f"None are posted right now. Legislatures post hearings a few days to a few weeks "
               f"ahead, mostly while in session. Follow {name} by RSS to hear when one is.")
    src = sorted({h.get("source") for h in up if h.get("source")})
    q3a = (f"From {', '.join(src) if src else 'the official ' + name + ' website'}"
           f", the government's own site. Every hearing links to its official page. "
           f"Updated every 12 hours; last updated {asof}.")
    faq = [(q1, lead), (f"When are the next {name} {what}?", q2a),
           ("Where does this information come from?", q3a)]
    if has_downloads:
        faq.append((f"Can I add {name} hearings to my calendar?",
                    f"Yes. Subscribe to {SITE_URL}downloads/{code}.ics in Google, Apple or Outlook "
                    f"calendar, or download every {name} hearing as a spreadsheet (CSV). Free, CC BY 4.0."))
    ld = [
        {"@context": "https://schema.org", "@type": "FAQPage", "mainEntity": [
            {"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}}
            for q, a in faq]},
        {"@context": "https://schema.org", "@type": "HowTo", "name": h1,
         "step": [{"@type": "HowToStep", "position": i + 1, "text": s} for i, s in enumerate(steps)]},
        {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": "Govbot Public Hearings", "item": SITE_URL},
            {"@type": "ListItem", "position": 2, "name": name, "item": url}]},
    ]
    if shown:
        ld.append({"@context": "https://schema.org", "@type": "ItemList",
                   "name": f"Upcoming {name} {what}",
                   "itemListElement": [{"@type": "ListItem", "position": i + 1,
                                        "item": _event_ld(h, name)} for i, h in enumerate(shown)]})
    rows = []
    for h in shown:
        link = h.get("details_url") or h.get("witness_slip_url")
        cal = h.get("calendar_url") if not link else None
        bills = ", ".join(b["id"] for b in h.get("bills", [])[:12])
        rows.append(
            "<li><strong>" + e(_human_time(h)) + "</strong> · " + e(h.get("committee") or h.get("title"))
            + (f"<br><span>{e(h['title'][:240])}</span>" if h.get("title") and h.get("title") != h.get("committee") else "")
            + (f"<br><span>{e(h['location'])}</span>" if h.get("location") else "")
            + (f"<br><span>Bills: {e(bills)}</span>" if bills else "")
            + (f'<br><a href="{e(link)}" rel="noopener">This hearing on the official site ↗</a>' if link else "")
            + (f'<br><a href="{e(cal)}" rel="noopener">Source: the official meeting calendar ↗</a>' if cal else "")
            + "</li>")
    more = (f'<p>Showing {len(shown)} of {len(up)}. <a href="{e(SITE_URL)}#hg-{e(code)}">See them all</a>.</p>'
            if len(up) > len(shown) else "")
    dl = (f'<p><a href="../downloads/{e(code)}.ics">Add all {e(name)} hearings to my calendar (.ics)</a> · '
          f'<a href="../downloads/hearings-{e(code)}.csv">Spreadsheet (CSV)</a> · '
          f'<a href="../hearings/{e(code)}.xml">RSS</a></p>') if has_downloads else \
        f'<p><a href="../hearings/{e(code)}.xml">Follow by RSS</a></p>'
    desc = lead + (" " + q2a.split(". ")[0] + "." if up else "")
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(title)}</title>
<meta name="description" content="{e(desc[:300])}">
<link rel="canonical" href="{e(url)}">
<meta property="og:type" content="article">
<meta property="og:title" content="{e(h1)}">
<meta property="og:description" content="{e(lead)}">
<meta property="og:url" content="{e(url)}">
<meta property="og:image" content="{e(SITE_URL)}assets/og-hearings.png">
<meta name="twitter:card" content="summary_large_image">
<link rel="alternate" type="application/rss+xml" title="{e(name)} hearings" href="../hearings/{e(code)}.xml">
<style>
:root {{ --paper: #FBFAF5; --ink: #1B1A17; --line: #8E8B82; --link: #1747C9; color-scheme: light dark; }}
@media (prefers-color-scheme: dark) {{ :root {{ --paper: #1B1A17; --ink: #F3F1EA; --line: #8E8B82; --link: #8AB4FF; }} }}
body {{ margin: 0; background: var(--paper); color: var(--ink); font: 18px/1.55 Roboto, system-ui, -apple-system, "Segoe UI", sans-serif; }}
main {{ max-width: 760px; margin: 0 auto; padding: 24px 16px 56px; overflow-wrap: anywhere; }}
a {{ color: var(--link); text-underline-offset: 3px; }}
h1 {{ font-size: 34px; line-height: 1.15; margin: 18px 0 12px; font-weight: 500; }}
h2 {{ font-size: 22px; margin: 32px 0 8px; font-weight: 500; border-bottom: 1.5px solid var(--line); padding-bottom: 4px; }}
h3 {{ font-size: 18px; margin: 18px 0 4px; }}
.lead {{ font-size: 21px; }}
ol, ul {{ padding-left: 22px; }}
li {{ margin: 0 0 12px; }}
li span {{ font-size: 16px; }}
nav, footer {{ font-size: 15px; }}
footer {{ margin-top: 40px; border-top: 1.5px solid var(--line); padding-top: 12px; }}
</style>
<script type="application/ld+json">
{_jsonld(ld)}
</script>
</head>
<body>
<main>
<nav><a href="../">Govbot Public Hearings</a> › {e(name)}</nav>
<h1>{e(h1)}</h1>
<p class="lead">{e(lead)}</p>
{('<p>' + e(p['how_to']) + '</p>') if p.get('how_to') else ''}
<p><a href="{e(p.get('participate_url') or p.get('portal_url'))}" rel="noopener">{e((p.get('participate_label') or PART_LABEL.get(p.get('participation'))) if p.get('participate_url') else 'Official ' + name + ' legislature site')} ↗</a></p>
<h2>Steps</h2>
<ol>{''.join('<li>' + e(s) + '</li>' for s in steps)}</ol>
{('<h2>Tips</h2><ul>' + ''.join('<li>' + e(t) + '</li>' for t in tips) + '</ul>') if tips else ''}
<h2>Upcoming {e(name)} {what}</h2>
{('<ul>' + ''.join(rows) + '</ul>') if rows else '<p>' + e(q2a) + '</p>'}
{more}{dl}
<h2>FAQs</h2>
{''.join('<h3>' + e(q) + '</h3><p>' + e(a) + '</p>' for q, a in faq)}
<footer>
<p>Data as of {e(asof)}, from each government's own website. Built by <a href="https://getgovbot.org/" rel="noopener">Govbot</a>, an open-source civic data project from Chi Hack Night. <a href="https://github.com/frankies2727/govbot-public-hearings" rel="noopener">Data and code on GitHub</a> (CC BY 4.0).</p>
<p><a href="../">See every place on the map</a></p>
</footer>
</main>
</body>
</html>
"""


def write_place_pages(doc, participation_path, out_dir, sitemap_path, downloads_dir=None):
    """Write site/places/<slug>.html for every place + site/sitemap.xml. Returns the count."""
    places = participation_jurisdictions(participation_path)
    try:
        pj = json.loads(Path(participation_path).read_text())
        rows = pj.get("jurisdictions", [])
        how = {r["code"]: r.get("how_to", "") for r in rows}
        tool = {r["code"]: r["participate_url"] for r in rows if r.get("participate_url")}
        tool_label = {r["code"]: r["participate_label"] for r in rows if r.get("participate_label")}
        tips = pj.get("tips", [])
    except (OSError, ValueError):
        how, tool, tool_label, tips = {}, {}, {}, []
    for j in list(doc.get("jurisdictions", [])) + list(JURISDICTIONS.values()):
        places.setdefault(j["code"], {k: j[k] for k in ("code", "name", "participation", "portal_url")})
        if j.get("how_to"):
            how.setdefault(j["code"], j["how_to"])
        if j.get("participate_url"):
            tool.setdefault(j["code"], j["participate_url"])
            if j.get("participate_label"):
                tool_label.setdefault(j["code"], j["participate_label"])
    dl = set()
    if downloads_dir and (Path(downloads_dir) / "manifest.json").exists():
        dl = {m["code"] for m in json.loads((Path(downloads_dir) / "manifest.json").read_text())["places"]}
    out = Path(out_dir)
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    urls = [SITE_URL]
    for code, p in sorted(places.items(), key=lambda kv: kv[1]["name"]):
        p = dict(p, how_to=how.get(code, ""), participate_url=tool.get(code), participate_label=tool_label.get(code))
        slug = place_slug(code, p["name"])
        (out / f"{slug}.html").write_text(
            place_page(p, doc.get("hearings", []), doc["generated_at"], code in dl, tips), encoding="utf-8")
        urls.append(SITE_URL + f"places/{slug}.html")
    sm = ['<?xml version="1.0" encoding="UTF-8"?>',
          '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    sm += [f"  <url><loc>{u}</loc></url>" for u in urls]
    sm.append("</urlset>")
    Path(sitemap_path).write_text("\n".join(sm) + "\n")
    return len(urls) - 1


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--jurisdictions", default="il,wa,ma,ak,or,ct,dc,mi,mp,nc,oh,pr,chi,cook,cle,cpd,cps,cta,ia,ny,usa,us",
                    help="Comma-separated codes to scrape live (default: il,wa,ma,ak,chi,us; "
                         "'us' = federal comment periods from Regulations.gov)")
    ap.add_argument("--from-fixtures", default=None,
                    help="Build offline from a raw fixtures dir (no network)")
    ap.add_argument("--slips", action="store_true",
                    help="Attempt best-effort witness-slip count enrichment "
                         "(opt-in; the IL totals endpoint is currently unreliable)")
    ap.add_argument("--now", default=None,
                    help="Override generated_at (ISO, e.g. 2026-08-28T00:00:00Z) "
                         "— used for deterministic snapshots")
    ap.add_argument("--output", "-o", default="-", help="Output path (default: stdout)")
    ap.add_argument("--rss", default=None,
                    help="Also write an RSS 2.0 feed of the hearings to this path")
    ap.add_argument("--rss-feeds-dir", default=None,
                    help="Also write granular RSS 2.0 feeds into this directory: one "
                         "per bill (il-HB1643.xml), one per jurisdiction (wa.xml), and "
                         "one per hearing (hearing-<id>.xml), so readers can follow a "
                         "single bill, a whole state, or one hearing instead of the "
                         "entire calendar")
    ap.add_argument("--dashboard-data", default="",
                    help="govbot bill dataset (data.json) used to enrich hearing "
                         "bills with their govbot title + topic tags")
    ap.add_argument("--os-events", default=None,
                    help="Folder of Open States meeting-scraper output (<code>/event_*.json "
                         "plus an _ok file when that place's scraper finished): adds every "
                         "place in it to the live scrape")
    ap.add_argument("--data-dir", default=None,
                    help="Keep every meeting in this folder (data/<code>/<id>.json, a history "
                         "anyone can clone); a place whose scraper broke shows its stored "
                         "upcoming meetings instead of none")
    ap.add_argument("--downloads-dir", default=None,
                    help="Write CSV + iCalendar downloads of --data-dir into this folder")
    ap.add_argument("--place-data-dir", default=None,
                    help="Also write the page's data split by place here (index.json + <code>.json)")
    ap.add_argument("--places-dir", default=None,
                    help="Write one plain-HTML answer page per place here (site/places) and "
                         "a sitemap beside it, for search and AI answer engines")
    ap.add_argument("--participation", default=None,
                    help="participation.json — when given, an empty placeholder "
                         "per-jurisdiction RSS feed is written for every listed "
                         "state that has no live hearings yet, so residents can "
                         "subscribe before their state starts posting")
    args = ap.parse_args()

    now = (datetime.strptime(args.now, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
           if args.now else datetime.now(timezone.utc))

    confirmed = {}    # place -> when its saved meetings were last confirmed (its scraper broke since)
    if args.from_fixtures:
        hearings = build_from_fixtures(args.from_fixtures)
        source = "fixtures (offline snapshot)"
        codes = ["us", "il", "wa", "ma", "ak", "chi"]
    else:
        codes = [c.strip().lower() for c in args.jurisdictions.split(",") if c.strip()]
        begin = now - timedelta(days=WINDOW_BACK_DAYS)
        end = now + timedelta(days=WINDOW_FWD_DAYS)
        hearings = []
        if "il" in codes:
            hearings.extend(fetch_il(begin, end, with_slips=args.slips))
        if "wa" in codes:
            hearings.extend(fetch_wa(begin, end))
        if "ma" in codes:
            hearings.extend(fetch_ma(begin, end))
        if "ak" in codes:
            hearings.extend(fetch_ak(begin, end))
        if "chi" in codes:
            hearings.extend(fetch_chi(begin, end))
        if "ia" in codes:                    # Iowa's public hearings (its committee meetings come from Open States)
            hearings.extend(fetch_ia_hearings())
        if "ny" in codes:                    # New York's joint public hearing calendar
            hearings.extend(fetch_ny_hearings())
        if "or" in codes:                    # Oregon's committee meetings, from its own open data
            hearings.extend(fetch_or(now))
        if "ct" in codes:                    # Connecticut's calendar feed (committee meetings + public hearings)
            hearings.extend(fetch_ct())
        if "dc" in codes:                    # DC Council hearings (its Hearings Management System)
            hearings.extend(fetch_dc(now))
        if "mi" in codes:                    # Michigan's committee meetings (legislature.mi.gov)
            hearings.extend(fetch_mi())
        if "vt" in codes:                    # Vermont's committee agendas (legislature.vermont.gov)
            hearings.extend(fetch_vt())
        if "mp" in codes:                    # Northern Mariana Islands' upcoming committee meetings
            hearings.extend(fetch_mp())
        if "nc" in codes:                    # North Carolina's Legislative Calendar
            hearings.extend(fetch_nc())
        if "cps" in codes:                   # Chicago Board of Education (CPS): board + committee meetings
            hearings.extend(fetch_cps())
        if "cta" in codes:                   # Chicago Transit Board
            hearings.extend(fetch_cta(now))
        for code in LEGISTAR:                # local governments on Legistar (Cook County, Cleveland, …)
            if code in codes:
                hearings.extend(fetch_legistar(code, now))
        if "oh" in codes:                    # Ohio's committee meetings (the Legislature's own data service)
            hearings.extend(fetch_oh(now))
        if "pr" in codes:                    # Puerto Rico Senate's legislative calendar
            hearings.extend(fetch_pr())
        if "usa" in codes:                   # Congress's committee hearings
            hearings.extend(fetch_usa(now))
        if "us" in codes:                    # federal rules open for comment
            hearings.extend(fetch_us(now.date()))
        source = ("ilga.gov + leg.wa.gov + malegislature.gov + akleg.gov + "
                  "chicityclerkelms.chicago.gov + legis.iowa.gov + nyassembly.gov + oregonlegislature.gov + cga.ct.gov + lims.dccouncil.gov + "
                  "legislature.mi.gov + cnmileg.net + ncleg.gov + lis.state.oh.us + senado.pr.gov + legistar.com + cpsboe.org + transitchicago.com + senate.gov + docs.house.gov + "
                  "federalregister.gov (govbot scrape-hearings)")
        if args.os_events:
            # Places we scrape ourselves keep our own scraper; Open States fills the rest.
            os_codes = sorted(p.name for p in Path(args.os_events).iterdir()
                              if p.is_dir() and p.name not in OS_SKIP)
            os_hearings, os_ok = load_os_events(args.os_events, os_codes)
            hearings.extend(os_hearings)
            codes += [c for c in os_codes if c not in codes]
            source += " + each legislature's own site via Open States' meeting scrapers"
            print(f"Open States meetings: {len(os_hearings)} from {len(os_ok)} of "
                  f"{len(os_codes)} places", file=sys.stderr)
            if args.data_dir:
                broken = [c for c in os_codes if c not in os_ok]
                # A scraper cut off partway still left some meetings; add only the stored ones
                # it didn't get to, so nothing shows twice.
                have = {h["id"] for h in hearings}
                kept = [h for h in restore_from_archive(args.data_dir, broken, now)
                        if h["id"] not in have]
                hearings.extend(kept)
                if kept:
                    print(f"kept {len(kept)} stored meetings for places whose scraper broke",
                          file=sys.stderr)
                late = update_status(args.data_dir, os_codes, os_ok, os_hearings, now)
                # Saved copies say they're saved: the panel shows when they were last confirmed.
                try:
                    status = json.loads((Path(args.data_dir) / "_status.json").read_text())
                except (OSError, ValueError):
                    status = {}
                for c in broken:
                    if status.get(c, {}).get("last_ok"):
                        confirmed[c] = status[c]["last_ok"]
                for c in late:
                    print(f"::warning::the {c} meeting scraper has failed 3+ runs in a row "
                          f"(its site isn't answering; {c} shows its saved meetings meanwhile)",
                          file=sys.stderr)

    if args.participation:
        for code, j in participation_jurisdictions(args.participation).items():
            JURISDICTIONS.setdefault(code, j)
    for code, when in confirmed.items():
        if code in JURISDICTIONS:
            JURISDICTIONS[code]["last_confirmed"] = when

    if args.dashboard_data:
        n = enrich_from_govbot(hearings, args.dashboard_data)
        if n:
            print(f"enriched {n} hearing bills from govbot data", file=sys.stderr)

    if not args.from_fixtures:
        n = add_own_links(hearings)
        print(f"own links: {n} meetings got their own page instead of the calendar", file=sys.stderr)
    before = len(hearings)
    hearings[:] = drop_empty_and_repeats(hearings)
    print(f"tidy: left out {before - len(hearings)} repeated or empty entries", file=sys.stderr)

    if not args.from_fixtures:
        n = add_agenda_subjects(hearings, args.data_dir, now)
        print(f"agendas: {n} meetings got their topics from their own agenda", file=sys.stderr)

    if not args.from_fixtures:
        n = drop_dead_links(hearings, now)
        print(f"links: {n} meeting links gone (their rows link the official calendar)", file=sys.stderr)

    for h in hearings:                       # each bill once, its description beside it (not in the subject)
        tidy_bills(h)

    if args.data_dir and not args.from_fixtures:
        # Our own scrapers can't tell "none posted" from "site down", so their places
        # only ever add to the archive; Open States places also prune (see archive_hearings).
        ok = set(os_ok) if args.os_events else set()
        n = archive_hearings(hearings, args.data_dir, ok, now)
        print(f"data: {n} meeting files written to {args.data_dir}", file=sys.stderr)
        if args.downloads_dir:
            names = {c: j["name"] for c, j in JURISDICTIONS.items()}
            m = write_downloads(args.data_dir, args.downloads_dir, names, now)
            print(f"downloads: {m['meetings']} meetings, {len(m['places'])} places",
                  file=sys.stderr)

    n = add_topics(hearings)
    print(f"topics: {n} hearings matched one of Govbot's topics", file=sys.stderr)

    doc = assemble(hearings, codes, source, now)
    # Search covers every open federal comment period, not only the few the page lists.
    today = now.strftime("%Y-%m-%d")
    federal = [h for h in hearings if h["jurisdiction"] == "us"
               and (not h.get("scheduled_iso") or h["scheduled_iso"][:10] >= today)]
    federal.sort(key=lambda h: (h.get("scheduled_iso") or "9999", h["id"]))
    text = json.dumps(doc, indent=2, ensure_ascii=False) + "\n"
    if args.output == "-":
        sys.stdout.write(text)
    else:
        Path(args.output).write_text(text)
        print(f"wrote {len(doc['hearings'])} hearings "
              f"({', '.join(f'{k}:{v}' for k, v in doc['counts'].items()) or 'none'}) "
              f"to {args.output}", file=sys.stderr)

    if args.place_data_dir:
        n = write_place_data(doc, args.place_data_dir, federal)
        print(f"wrote the page's data for {n} places to {args.place_data_dir}", file=sys.stderr)

    if args.rss:
        Path(args.rss).write_text(to_rss(doc))
        print(f"wrote RSS feed to {args.rss}", file=sys.stderr)

    if args.places_dir and args.participation:
        n = write_place_pages(doc, args.participation, args.places_dir,
                              Path(args.places_dir).parent / "sitemap.xml", args.downloads_dir)
        print(f"wrote {n} place pages to {args.places_dir}", file=sys.stderr)

    if args.rss_feeds_dir:
        outdir = Path(args.rss_feeds_dir)
        outdir.mkdir(parents=True, exist_ok=True)
        feeds = all_feeds(doc, args.participation)
        for fname, xml in feeds.items():
            (outdir / fname).write_text(xml)
        print(f"wrote {len(feeds)} granular RSS feeds to {outdir}", file=sys.stderr)

    return 0


if __name__ == "__main__":
    sys.exit(main())
