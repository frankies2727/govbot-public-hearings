#!/usr/bin/env python3
"""Offline snapshot tests for the hearings scraper.

Pure parsers are exercised against the raw fixtures under __snapshots__/raw/,
and the whole offline build is diffed against __snapshots__/expected_hearings.json.
No network. Run: python3 scraper/test_scrape_hearings.py
Regenerate the snapshot after an intentional change: ./render-snapshots.sh
"""

import json
import unittest
from pathlib import Path

import main

HERE = Path(__file__).parent
RAW = HERE / "__snapshots__" / "raw"
EXPECTED = HERE / "__snapshots__" / "expected_hearings.json"
REQUIRED = {"id", "jurisdiction", "chamber", "committee", "status", "bills", "source"}


class IllinoisParser(unittest.TestCase):
    def test_active_hearing_with_bills(self):
        hearings = main.parse_il_hearings((RAW / "il_active.json").read_text(), "house")
        self.assertEqual(len(hearings), 1)
        h = hearings[0]
        self.assertEqual(h["id"], "il-house-3201-24010")
        self.assertEqual(h["status"], "scheduled")
        self.assertEqual([b["id"] for b in h["bills"]], ["HB25", "SB1486", "HB3049"])
        self.assertEqual(h["scheduled_iso"], "2026-09-09T14:00:00")
        self.assertIn("BillStatus", h["witness_slip_url"])

    def test_canceled_hearing_flagged(self):
        hearings = main.parse_il_hearings((RAW / "il_house.json").read_text(), "house")
        self.assertEqual(hearings[0]["status"], "canceled")

    def test_bad_json_is_empty_not_crash(self):
        self.assertEqual(main.parse_il_hearings("<html>nope</html>", "house"), [])

    def test_hearing_without_bills_links_its_own_page(self):
        row = json.loads((RAW / "il_active.json").read_text())[0]
        row = dict(row, subjectMatter="Subject matter only", longDescription="Revenue")
        h = main.parse_il_hearings(json.dumps([row]), "house")[0]
        self.assertEqual(h["bills"], [])
        self.assertEqual(h["witness_slip_url"], h["details_url"])

    def test_bill_links_use_reliable_bill_status_page(self):
        # Regression: the direct WitnessSlips endpoint returns an error page, so
        # user-facing links must point at the always-200 Bill Status page.
        hearings = main.parse_il_hearings((RAW / "il_active.json").read_text(), "house")
        h = hearings[0]
        self.assertIn("BillStatus", h["witness_slip_url"])
        self.assertNotIn("WitnessSlips", h["witness_slip_url"])
        for b in h["bills"]:
            self.assertIn("BillStatus", b["url"])
            self.assertIn(b["id"].replace("HB", "").replace("SB", ""), b["url"])


class WitnessSlips(unittest.TestCase):
    def test_error_page_returns_none(self):
        self.assertIsNone(main.parse_slip_counts((RAW / "il_slips_error.html").read_text()))

    def test_counts_parsed(self):
        counts = main.parse_slip_counts((RAW / "il_slips_counts.html").read_text())
        self.assertEqual(counts, {"proponents": 1204, "opponents": 318, "no_position": 45})


class WashingtonParser(unittest.TestCase):
    def test_meetings_parsed(self):
        meetings = main.parse_wa_meetings((RAW / "wa_meetings.xml").read_text())
        self.assertEqual(len(meetings), 8)
        self.assertTrue(all(m["timezone"] == "America/Los_Angeles" for m in meetings))
        self.assertTrue(all(m["id"].startswith("wa-") for m in meetings))

    def test_empty_items(self):
        self.assertEqual(main.parse_wa_items((RAW / "wa_items_empty.xml").read_text()), [])

    def test_bad_xml_is_empty(self):
        self.assertEqual(main.parse_wa_meetings("not xml"), [])

    def test_public_hearing_links_sign_in_on_that_meeting(self):
        # A meeting with bills up for public hearing opens Committee Sign-In on that
        # exact meeting (committee + meeting preselected), not CSI's front page.
        m = next(m for m in main.parse_wa_meetings((RAW / "wa_meetings.xml").read_text())
                 if m["_signin"][0] == "Joint")
        agency, cid = m["_signin"]
        agenda = m["_agenda_id"]
        main.wa_attach_bills(m, ["HB1234"])
        self.assertEqual(m["witness_slip_url"],
                         f"https://app.leg.wa.gov/csi/Joint?selectedCommittee={cid}&selectedMeeting={agenda}")
        self.assertNotIn("_signin", m)
        self.assertNotIn("_agenda_id", m)

    def test_work_session_has_no_sign_in(self):
        # Interim work sessions take no sign-in testimony (CSI doesn't list them).
        m = main.parse_wa_meetings((RAW / "wa_meetings.xml").read_text())[0]
        main.wa_attach_bills(m, [])
        self.assertIsNone(m["witness_slip_url"])
        self.assertTrue(m["details_url"].startswith("https://app.leg.wa.gov/committeeschedules/Home/Agenda/"))

    def test_sign_in_needs_a_csi_chamber(self):
        self.assertIsNone(main.wa_signin_url("Other", "21488", "33497"))
        self.assertIsNone(main.wa_signin_url("Senate", "", "33497"))


class MassachusettsParser(unittest.TestCase):
    def _hearing(self, eid):
        return main.parse_ma_hearing((RAW / f"ma_hearing_{eid}.json").read_text())

    def test_list_ids_extracted_in_order(self):
        ids = main.parse_ma_hearing_list((RAW / "ma_hearings.json").read_text())
        self.assertEqual(ids[:2], [5769, 5774])

    def test_hearing_with_bills(self):
        h = self._hearing(5769)
        self.assertEqual(h["id"], "ma-joint-5769")
        self.assertEqual(h["chamber"], "joint")
        self.assertEqual(h["status"], "scheduled")
        self.assertEqual(h["scheduled_iso"], "2026-09-10T09:00:00")
        bills = {b["id"]: b for b in h["bills"]}
        self.assertIn("H5516", bills)
        self.assertTrue(bills["H5516"]["url"].startswith("https://malegislature.gov/Bills/194/"))
        # The bill name is carried from MA's own feed (MA isn't in govbot data).
        self.assertIn("condominium", bills["H5516"]["title"].lower())
        # Written testimony is submitted on the hearing's own page.
        self.assertEqual(h["witness_slip_url"], "https://malegislature.gov/Events/Hearings/Detail/5769")
        self.assertEqual(h["witness_slip_url"], h["details_url"])

    def test_location_has_room_and_address(self):
        # "437" alone is context-free; the room is labeled and the State House
        # address folded in.
        self.assertEqual(self._hearing(5697)["location"],
                         "Room 437 · 24 Beacon Street · Boston, MA")

    def test_canceled_status(self):
        self.assertEqual(self._hearing(5675)["status"], "canceled")

    def test_null_heavy_record_is_tolerated(self):
        # 5768 has null Name/CommitteeCode/GeneralCourtNumber; must not crash and
        # falls back to the Description for its title.
        h = self._hearing(5768)
        self.assertEqual(h["committee"], "Committee")
        self.assertTrue(h["title"])

    def test_bad_json_is_none_not_crash(self):
        self.assertIsNone(main.parse_ma_hearing("<html>nope</html>"))
        self.assertEqual(main.parse_ma_hearing_list("nope"), [])


class AlaskaParser(unittest.TestCase):
    def setUp(self):
        self.hearings = main.parse_ak_meetings((RAW / "ak_meetings.json").read_text())
        self.by_id = {h["id"]: h for h in self.hearings}

    def test_standing_committee_parsed(self):
        h = next(h for h in self.hearings if h["committee"] == "Resources" and h["chamber"] == "house")
        self.assertEqual(h["scheduled_iso"], "2026-09-10T13:00:00")
        self.assertEqual(h["status"], "scheduled")
        self.assertEqual(h["jurisdiction"], "ak")
        self.assertEqual(h["bills"], [])
        self.assertTrue(h["details_url"].startswith("https://www.akleg.gov/"))
        self.assertNotIn(" ", h["details_url"])  # spaces encoded
        # Alaska has no per-meeting comment form, so the row links the meeting page.
        self.assertIsNone(h["witness_slip_url"])

    def test_all_caps_committee_titlecased(self):
        self.assertTrue(any(h["committee"] == "Legislative Council" for h in self.hearings))

    def test_joint_committee_deduped_across_chambers(self):
        # LEGISLATIVE COUNCIL is listed once per chamber; collapses to one joint row.
        lc = [h for h in self.hearings if h["committee"] == "Legislative Council"]
        self.assertEqual(len(lc), 1)
        self.assertEqual(lc[0]["chamber"], "joint")

    def test_canceled_status(self):
        self.assertTrue(any(h["status"] == "canceled" for h in self.hearings))

    def test_location_abbreviations_expanded(self):
        h = next(h for h in self.hearings if h["committee"] == "Resources")
        self.assertEqual(h["location"], "Anchorage Legislative Information Office DENALI Room")

    def test_bad_json_is_empty_not_crash(self):
        self.assertEqual(main.parse_ak_meetings("<html>nope</html>"), [])
        self.assertEqual(main.parse_ak_meetings('{"Basis": {}}'), [])


class ChicagoParser(unittest.TestCase):
    def setUp(self):
        self.hearings = main.parse_chi_meetings((RAW / "chi_meetings.json").read_text())

    def test_public_hearing_with_comment_deadline(self):
        h = next(h for h in self.hearings if "Morgan Park Commons" in h["title"])
        self.assertEqual(h["jurisdiction"], "chi")
        self.assertEqual(h["committee"], "Committee on Finance")
        # eLMS gives UTC; the record is Chicago wall-clock time (16:30 UTC = 10:30 CST).
        self.assertEqual(h["scheduled_iso"], "2026-11-30T10:30:00")
        self.assertEqual(h["timezone"], "America/Chicago")
        # The deadline moves to its own field; the subject keeps the rest.
        self.assertEqual(h["comment_deadline"], "2026-11-27T10:30:00")
        self.assertNotIn("Deadline", h["title"])
        self.assertTrue(h["title"].startswith("IRC 147(f) required Public Hearing"))
        self.assertTrue(h["details_url"].startswith("https://chicityclerkelms.chicago.gov/Meeting/?meetingId="))
        # The Notice PDF says where to send written comments.
        self.assertIsNone(h["witness_slip_url"])   # the notice file only downloads; the meeting page shows it

    def test_full_council_meeting_kept(self):
        h = next(h for h in self.hearings if h["committee"] == "City Council")
        self.assertEqual(h["status"], "scheduled")
        self.assertEqual(h["scheduled_iso"], "2026-12-08T10:00:00")

    def test_every_row_valid(self):
        self.assertEqual(len(self.hearings), 12)
        self.assertEqual(len({h["id"] for h in self.hearings}), 12)

    def test_deadline_variants(self):
        f = main.chi_comment_deadline
        self.assertEqual(f("Written Public Comment Deadline: November 27 2026, 10:30 AM Votes may be taken."),
                         ("2026-11-27T10:30:00", "Votes may be taken."))
        self.assertEqual(f("Public Comment Deadline: December 2, 2026, 12:30 PM"), ("2026-12-02T12:30:00", ""))
        self.assertEqual(f("Change of Times Only to 10:00 AM"), (None, "Change of Times Only to 10:00 AM"))

    def test_agenda_pdf_items(self):
        bills = main.parse_chi_agenda_text((RAW / "chi_agenda_housing.txt").read_text())
        self.assertEqual([b["id"] for b in bills][:2], ["O2026-0029491", "O2026-0029492"])
        self.assertEqual(len(bills), len({b["id"] for b in bills}))
        self.assertIsNone(bills[0]["url"])
        many = "\n".join(f"{i}. (O2026-{i:07d}) Item {i}." for i in range(100))
        self.assertEqual(len(main.parse_chi_agenda_text(many)), main.CHI_AGENDA_MAX)
        self.assertEqual(main.parse_chi_agenda_text(""), [])
        # Other committees' layouts: bracketed ids and permit tables.
        self.assertEqual([x["id"] for x in main.parse_chi_agenda_text(
            "Divvy for Everyone [O2026-0028871]\nOr2026-0029323   28   555 W Roosevelt Road\n")], ["O2026-0028871", "Or2026-0029323"])

    def test_agenda_pdfs_only_for_committees(self):
        doc = {"data": [
            {"meetingId": "AA", "body": "Committee on Finance", "files": [{"attachmentType": "Agenda", "path": "https://x/a.pdf"}]},
            {"meetingId": "BB", "body": "City Council", "files": [{"attachmentType": "Agenda", "path": "https://x/b.pdf"}]},
            {"meetingId": "CC", "body": "Committee on Zoning", "files": [{"attachmentType": "Notice", "path": "https://x/c.pdf"}]}]}
        self.assertEqual(main.chi_agenda_pdfs(json.dumps(doc)), {"chi-aa": "https://x/a.pdf"})

    def test_bad_json_is_empty_not_crash(self):
        self.assertEqual(main.parse_chi_meetings("<html>nope</html>"), [])
        self.assertEqual(main.parse_chi_meetings('{"data": [{"meetingId": "x"}]}'), [])


class PastFilter(unittest.TestCase):
    def test_past_hearings_dropped_future_kept(self):
        from datetime import datetime, timezone
        base = {"jurisdiction": "il", "chamber": "house", "committee": "C",
                "status": "scheduled", "bills": [], "source": "ilga.gov"}
        hearings = [
            {**base, "id": "past", "scheduled_iso": "2026-08-01T10:00:00"},
            {**base, "id": "today", "scheduled_iso": "2026-08-28T09:00:00"},
            {**base, "id": "future", "scheduled_iso": "2026-09-10T10:00:00"},
            {**base, "id": "undated", "scheduled_iso": None},
        ]
        doc = main.assemble(hearings, ["il"], "src", datetime(2026, 8, 28, tzinfo=timezone.utc))
        ids = {h["id"] for h in doc["hearings"]}
        self.assertEqual(ids, {"today", "future", "undated"})


class GovbotEnrichment(unittest.TestCase):
    def test_matches_bills_and_attaches_title_tags(self):
        import tempfile, os
        fake = {"bills": [
            {"state": "il", "id": "HB 1643", "title": "Restorative justice pilot",
             "tags": ["criminal justice"]},
            {"state": "il", "id": "HB25", "title": "Housing credit", "tags": ["housing"]},
        ]}
        f = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
        json.dump(fake, f); f.close()
        try:
            hearings = main.build_from_fixtures(RAW)
            matched = main.enrich_from_govbot(hearings, f.name)
        finally:
            os.unlink(f.name)
        self.assertEqual(matched, 2)
        bills = {b["id"]: b for h in hearings for b in h["bills"]}
        self.assertEqual(bills["HB1643"]["govbot_title"], "Restorative justice pilot")
        self.assertEqual(bills["HB25"]["govbot_tags"], ["housing"])
        # a bill govbot doesn't track gets no enrichment
        self.assertNotIn("govbot_title", bills["SB1486"])

    def test_missing_data_is_noop(self):
        hearings = main.build_from_fixtures(RAW)
        self.assertEqual(main.enrich_from_govbot(hearings, "/no/such/data.json"), 0)


class Snapshot(unittest.TestCase):
    def test_offline_build_matches_snapshot(self):
        from datetime import datetime, timezone
        hearings = main.build_from_fixtures(RAW)
        main.add_topics(hearings)                     # as main() does before assemble
        doc = main.assemble(hearings, ["us", "il", "wa", "ma", "ak", "chi"], "fixtures (offline snapshot)",
                            datetime(2026, 8, 28, tzinfo=timezone.utc))
        expected = json.loads(EXPECTED.read_text())
        self.assertEqual(doc, expected,
                         "offline build drifted from snapshot; run render-snapshots.sh "
                         "if the change was intentional")

    def test_every_record_has_required_fields(self):
        expected = json.loads(EXPECTED.read_text())
        for h in expected["hearings"]:
            self.assertTrue(REQUIRED.issubset(h), f"{h.get('id')} missing fields")


class RssFeed(unittest.TestCase):
    def test_feed_is_well_formed_and_complete(self):
        import xml.etree.ElementTree as ET
        doc = json.loads(EXPECTED.read_text())
        xml = main.to_rss(doc)
        root = ET.fromstring(xml)  # raises if malformed
        items = root.findall(".//item")
        self.assertEqual(len(items), len(doc["hearings"]))
        # every item carries a title, link and stable guid
        for it in items:
            self.assertTrue((it.findtext("title") or "").strip())
            self.assertTrue((it.findtext("guid") or "").strip())

    def test_canceled_hearing_flagged_in_title(self):
        doc = json.loads(EXPECTED.read_text())
        xml = main.to_rss(doc)
        self.assertIn("[CANCELED]", xml)

    def test_stylesheet_pi(self):
        # Root feed points at feed.xsl; granular feeds one dir down at ../feed.xsl.
        doc = json.loads(EXPECTED.read_text())
        self.assertIn('<?xml-stylesheet type="text/xsl" href="feed.xsl"?>',
                      main.to_rss(doc))
        feeds = main.jurisdiction_feeds(doc)
        self.assertTrue(feeds)
        self.assertIn('href="../feed.xsl"', next(iter(feeds.values())))

    def test_central_time_pubdate(self):
        # Feed dates are Central (CST/CDT), not UTC.
        xml = main.to_rss(json.loads(EXPECTED.read_text()))
        self.assertTrue(("-0500" in xml) or ("-0600" in xml))
        self.assertNotIn("+0000", xml)


class BillFeeds(unittest.TestCase):
    def _distinct_bills(self, doc):
        keys = set()
        for h in doc["hearings"]:
            for b in h.get("bills", []):
                keys.add((h["jurisdiction"], main._norm_bill_id(b["id"])))
        return keys

    def test_one_wellformed_feed_per_distinct_bill(self):
        import xml.etree.ElementTree as ET
        doc = json.loads(EXPECTED.read_text())
        feeds = main.bill_feeds(doc)
        self.assertEqual(len(feeds), len(self._distinct_bills(doc)))
        for fname, xml in feeds.items():
            self.assertTrue(fname.endswith(".xml"))
            root = ET.fromstring(xml)  # raises if malformed
            self.assertTrue(root.findall(".//item"))

    def test_feed_lists_only_that_bills_hearings(self):
        doc = json.loads(EXPECTED.read_text())
        feeds = main.bill_feeds(doc)
        for h in doc["hearings"]:
            for b in h.get("bills", []):
                fname = main.bill_feed_name(h["jurisdiction"], b["id"])
                self.assertIn(fname, feeds)
                # the hearing's committee title appears in its bill's feed
                self.assertIn(h["id"], feeds[fname])

    def test_feed_name_normalizes_id(self):
        self.assertEqual(main.bill_feed_name("il", "HB 1643"), "il-HB1643.xml")
        self.assertEqual(main.bill_feed_name("wa", "SB-5001"), "wa-SB5001.xml")


class JurisdictionAndHearingFeeds(unittest.TestCase):
    def setUp(self):
        self.doc = json.loads(EXPECTED.read_text())

    def test_one_feed_per_jurisdiction(self):
        import xml.etree.ElementTree as ET
        feeds = main.jurisdiction_feeds(self.doc)
        codes = {h["jurisdiction"] for h in self.doc["hearings"]}
        self.assertEqual(set(feeds), {main.jurisdiction_feed_name(c) for c in codes})
        for code in codes:
            xml = feeds[main.jurisdiction_feed_name(code)]
            root = ET.fromstring(xml)
            n = sum(h["jurisdiction"] == code for h in self.doc["hearings"])
            self.assertEqual(len(root.findall(".//item")), n)

    def test_one_feed_per_hearing_single_item(self):
        import xml.etree.ElementTree as ET
        feeds = main.hearing_feeds(self.doc)
        self.assertEqual(len(feeds), len(self.doc["hearings"]))
        for h in self.doc["hearings"]:
            xml = feeds[main.hearing_feed_name(h["id"])]
            self.assertEqual(len(ET.fromstring(xml).findall(".//item")), 1)

    def test_hearing_feed_name_is_prefixed_and_safe(self):
        self.assertEqual(main.hearing_feed_name("wa-other-33551"),
                         "hearing-wa-other-33551.xml")
        self.assertEqual(main.hearing_feed_name("il/house 1"), "hearing-il-house-1.xml")

    def test_all_feeds_names_are_unique_across_types(self):
        # bill, jurisdiction, and hearing filenames must never collide.
        names = list(main.bill_feeds(self.doc)) + \
            list(main.jurisdiction_feeds(self.doc)) + \
            list(main.hearing_feeds(self.doc))
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(set(main.all_feeds(self.doc)), set(names))


class Federal(unittest.TestCase):
    def setUp(self):
        self.recs = main.parse_fr_documents((RAW / "fr_documents.json").read_text())

    def test_open_comment_periods_parsed(self):
        self.assertEqual(len(self.recs), 20)   # 6 rules + 2 notices of each of 7 kinds
        for h in self.recs:
            self.assertEqual(h["jurisdiction"], "us")
            self.assertTrue(REQUIRED.issubset(h), f"{h.get('id')} missing fields")
            self.assertEqual(h["source"], "federalregister.gov")
            self.assertTrue(h["scheduled_display"].startswith("Comments due "))
            # the rule's title rides along on the single "bill" so the UI shows it
            self.assertTrue(h["bills"][0].get("title"))
        closes = [h["scheduled_iso"] for h in self.recs]
        self.assertEqual(closes, sorted(closes))  # soonest-closing first

    def test_link_is_the_rules_own_comment_form(self):
        census = next(h for h in self.recs if h["committee"] == "Census Bureau" and not h.get("category"))
        self.assertTrue(census["witness_slip_url"].startswith("https://www.regulations.gov/commenton/"))
        self.assertEqual(census["bills"][0]["id"], census["witness_slip_url"].rsplit("/", 1)[-1])
        self.assertTrue(census["details_url"].startswith("https://www.federalregister.gov/documents/"))

    def test_no_online_form_links_the_federal_register_page(self):
        fdic = next(h for h in self.recs if h["committee"] == "Federal Deposit Insurance Corporation"
                    and not h.get("category"))
        self.assertEqual(fdic["witness_slip_url"], fdic["details_url"])
        self.assertEqual(fdic["location"], "Online · Federal Register")

    def test_bad_json_is_empty(self):
        self.assertEqual(main.parse_fr_documents("<html>down</html>"), [])

    def test_preview_shows_the_seven_closing_soonest(self):
        from datetime import date
        # 208 open rules (a real day's count) -> the 7 closing soonest.
        rule = next(h for h in self.recs if not h.get("category"))
        many = [dict(rule, id=f"us-{i:03d}", scheduled_iso=f"2026-{10 + i % 3}-{1 + i % 28:02d}")
                for i in range(208)]
        shown, meta = main.federal_preview(many, date(2026, 10, 10))
        self.assertEqual(len(shown), main.SHOW_MAX)
        self.assertEqual(shown, sorted(many, key=lambda h: (h["scheduled_iso"], h["id"]))[:7])
        self.assertEqual(meta["open_total"], 208)
        self.assertEqual(meta["full_list_url"],
                         "https://www.federalregister.gov/documents/search?"
                         "conditions%5Bcomment_date%5D%5Bgte%5D=10%2F10%2F2026"
                         "&conditions%5Btype%5D%5B%5D=PRORULE&conditions%5Btype%5D%5B%5D=RULE")
        # A short list shows all of it.
        rules = [h for h in self.recs if not h.get("category")]
        self.assertEqual(len(main.federal_preview(rules[:2], date(2026, 10, 10))[0]), 2)

    def test_notice_categories(self):
        cat = main.fr_notice_category
        self.assertEqual(cat("Agency Information Collection Activities; Comment Request"), "paperwork")
        self.assertEqual(cat("Request for Information: Nationwide Implementation of Prehospital Blood Transfusion"), "rfi")
        self.assertEqual(cat("Privacy Act of 1974; System of Records"), "privacy")
        self.assertEqual(cat("Draft Environmental Impact Statement for the Ambler Road"), "environment")
        self.assertEqual(cat("Sunshine Act Meetings"), "meetings")
        self.assertEqual(cat("Application for Permit To Drill"), "permits")
        self.assertEqual(cat("New Postal Products"), "other")
        # The fixture's 6 rules carry no category; its 14 notices all do.
        self.assertEqual(sum(1 for h in self.recs if not h.get("category")), 6)

    def test_preview_keeps_two_notices_per_kind(self):
        from datetime import date
        shown, meta = main.federal_preview(self.recs, date(2026, 10, 10))
        notices = [h for h in shown if h.get("category")]
        self.assertEqual(meta["notice_total"], 14)
        cats = meta["notice_categories"]
        self.assertEqual([c["key"] for c in cats],
                         ["rfi", "environment", "permits", "meetings", "privacy", "paperwork", "other"])
        self.assertTrue(all(c["total"] == 2 for c in cats))
        self.assertEqual(len(notices), 14)   # every kind has <= NOTICE_SHOW here
        self.assertIn("conditions%5Btype%5D%5B%5D=NOTICE", meta["notice_list_url"])
        # A kind with more than NOTICE_SHOW open shows only the soonest NOTICE_SHOW.
        note = next(h for h in self.recs if h.get("category") == "paperwork")
        many = [dict(note, id=f"us-n{i:02d}", scheduled_iso=f"2026-11-{1 + i:02d}") for i in range(12)]
        shown, meta = main.federal_preview(many, date(2026, 10, 10))
        self.assertEqual(main.NOTICE_SHOW, 2)
        self.assertEqual([h["id"] for h in shown], ["us-n00", "us-n01"])
        self.assertEqual(meta["notice_categories"][0]["total"], 12)

    def test_us_sorts_first(self):
        from datetime import datetime, timezone
        hearings = main.build_from_fixtures(RAW)
        doc = main.assemble(hearings, ["us", "il", "wa"], "x",
                            datetime(2026, 8, 28, tzinfo=timezone.utc))
        self.assertEqual(doc["hearings"][0]["jurisdiction"], "us")
        self.assertEqual(doc["jurisdictions"][0]["code"], "us")


class IowaPublicHearings(unittest.TestCase):
    """legis.iowa.gov's Public Hearings list (real page, Nov 2026)."""
    PAGE = (RAW / "ia_public_hearings.html").read_text()

    def test_each_hearing_links_its_own_notice_and_bill(self):
        hs = main.parse_ia_public_hearings(self.PAGE)
        self.assertEqual(len(hs), 5)
        h = next(x for x in hs if x["id"] == "ia-hearing-42707")
        self.assertEqual(h["scheduled_iso"], "2026-04-21T09:00:00")
        self.assertEqual(h["details_url"], main.IA_HEARINGS + "?meetingID=42707&action=viewHearingPDF")
        self.assertEqual([b["id"] for b in h["bills"]], ["SF2472"])
        self.assertTrue(h["bills"][0]["url"].startswith("https://www.legis.iowa.gov/legislation/BillBook?ga=91&ba=SF"))
        self.assertEqual(h["chamber"], "senate")
        self.assertIsNone(h["witness_slip_url"])           # "Sign up Closed"
        self.assertTrue(all(REQUIRED <= set(x) for x in hs))

    def test_open_sign_up_is_the_hearings_own_form(self):
        import re
        page = re.sub(r"<td>\s*Sign up Closed\s*</td>",
                      '<td><a href="?action=signUp&amp;meetingID=42707">Sign Up / Comment</a></td>', self.PAGE, count=1)
        h = main.parse_ia_public_hearings(page)[0]
        self.assertEqual(h["witness_slip_url"], main.IA_HEARINGS + "?action=signUp&meetingID=42707")

    def test_bad_page_is_empty(self):
        self.assertEqual(main.parse_ia_public_hearings("<html></html>"), [])


class NewYorkPublicHearings(unittest.TestCase):
    """The Legislature's joint Public Hearing Calendar (real page, Nov 25, 2026 release)."""
    PAGE = (RAW / "ny_public_hearings.html").read_text()

    def test_hearings_with_their_own_notice(self):
        hs = main.parse_ny_public_hearings(self.PAGE)
        self.assertEqual(len(hs), 5)
        h = hs[0]
        self.assertEqual(h["id"], "ny-hearing-1528")
        self.assertEqual(h["scheduled_iso"], "2026-11-30T11:00:00")
        self.assertEqual(h["chamber"], "joint")
        self.assertTrue(h["committee"].startswith("Assembly Standing Committee on Codes · "))
        self.assertEqual(h["title"], "Artificial Intelligence in Law Enforcement")
        self.assertEqual(h["details_url"], "https://nyassembly.gov/comm/?id=7&sec=story&story=120001")
        self.assertTrue(all(REQUIRED <= set(x) for x in hs))

    def test_january_hearing_on_a_december_calendar_is_next_year(self):
        page = self.PAGE.replace("November 25, 2026", "December 20, 2026").replace("<span>Nov. 30</span>", "<span>Jan. 6</span>", 1)
        self.assertEqual(main.parse_ny_public_hearings(page)[0]["scheduled_iso"][:10], "2027-01-06")

    def test_bad_page_is_empty(self):
        self.assertEqual(main.parse_ny_public_hearings("<html></html>"), [])


class OregonMeetings(unittest.TestCase):
    """api.oregonlegislature.gov open data (real responses, Nov 2026)."""

    def load(self):
        return main.parse_or_meetings((RAW / "or_meetings.json").read_text(), (RAW / "or_agenda_items.json").read_text(),
                                      [(RAW / "or_committees.json").read_text()])

    def test_meetings_link_their_own_agenda(self):
        hs = self.load()
        self.assertEqual(len(hs), 42)
        h = hs[0]
        self.assertEqual(h["committee"], "Blue Economy")
        self.assertEqual(h["chamber"], "joint")
        self.assertEqual(h["scheduled_iso"], "2026-11-30T13:00:00")
        self.assertEqual(h["details_url"], "https://olis.oregonlegislature.gov/liz/2025I1/Downloads/CommitteeAgenda/JTFBE/2026-11-30-13-00")
        self.assertTrue(h["title"].startswith("Public hearing: "))
        self.assertTrue(all(REQUIRED <= set(x) for x in hs))
        self.assertEqual(len({x["id"] for x in hs}), len(hs))

    def test_invited_speakers_only_is_said_once_at_the_end(self):
        t = next(h["title"] for h in self.load() if h["committee"] == "Early Childhood")
        self.assertEqual(t, "Child Savings Accounts (invited speakers only)")

    def test_bad_json_is_empty(self):
        self.assertEqual(main.parse_or_meetings("x", "", []), [])


class ConnecticutCalendar(unittest.TestCase):
    """cga.ct.gov's calendar feed (real events, Nov 28, 2026)."""

    def load(self):
        return main.parse_ct_events((RAW / "ct_calendar_events.json").read_text())

    def test_committee_meetings_and_hearings_only(self):
        hs = self.load()
        self.assertEqual(len(hs), 9)                       # 60 events, most are flag raisings and press events
        self.assertNotIn("Flag Raising", " ".join(h["committee"] for h in hs))
        self.assertTrue(all(REQUIRED <= set(h) for h in hs))

    def test_agenda_when_posted_else_the_public_calendar_never_the_feed(self):
        hs = {h["id"]: h for h in self.load()}
        fiscal = next(h for h in hs.values() if "Fiscal Accountability" in h["committee"])
        self.assertTrue(fiscal["details_url"].startswith("https://www.cga.ct.gov/2026/APPdata/"))
        for h in hs.values():
            self.assertFalse(main.is_feed(h.get("details_url") or h.get("calendar_url")))
            self.assertTrue(main.has_official_link(h))

    def test_public_hearing_room_and_clean_name(self):
        ph = next(h for h in self.load() if h["title"] == "Public hearing")
        self.assertIn("Room 2C · Legislative Office Building, Hartford", ph["location"])
        rr = next(h for h in self.load() if h["committee"] == "Regulation Review Committee Meeting")
        self.assertEqual(rr["scheduled_iso"], "2026-12-15T11:00:00")

    def test_bad_feed_is_empty(self):
        self.assertEqual(main.parse_ct_events("<html>"), [])


class MorePlaces(unittest.TestCase):
    """DC, Michigan, the Northern Mariana Islands and North Carolina, each from its own site."""

    def test_dc_hearings(self):
        rows = main.parse_dc_hearings((RAW / "dc_hearings.json").read_text())
        self.assertEqual(len(rows), 15)
        health = next(r for r in rows if r["id"] == "dc-3466")
        self.assertEqual(health["title"], "")                   # the bills carry their own names
        self.assertEqual(health["bills"][0]["title"], "Personal Medical Record Fee Exemption Amendment Act of 2025")
        self.assertEqual(health["details_url"], "https://lims.dccouncil.gov/Hearings/hearings/3466")
        self.assertEqual(health["witness_slip_url"], "https://lims.dccouncil.gov/Hearings/register-to-testify/3466")
        cow = next(r for r in rows if r["id"] == "dc-3491")          # a business meeting: no testimony
        self.assertIsNone(cow["witness_slip_url"])
        self.assertIn("B260259", [b["id"] for b in cow["bills"]])
        self.assertNotIn("Additional Meeting", cow["title"])
        self.assertEqual(cow["scheduled_iso"], "2026-12-01T11:00:00")

    def test_michigan(self):
        self.assertEqual(main.parse_mi_meeting_list((RAW / "mi_meetings.html").read_text()),
                         [("6211", "house"), ("6213", "house")])
        r = main.parse_mi_meeting((RAW / "mi_meeting_6211.html").read_text(), "6211", "house")
        self.assertEqual((r["committee"], r["scheduled_iso"], r["location"]),
                         ("Finance", "2026-12-01T10:30:00", "Room 521, House Office Building"))
        self.assertEqual([b["id"] for b in r["bills"]], ["HB6207", "SB1026", "SB1027", "SB1029", "SB1030"])
        self.assertEqual(r["bills"][0]["url"], "https://www.legislature.mi.gov/Bills/Bill?ObjectName=2025-HB-6207")
        self.assertEqual(r["title"], "")                        # each bill's description sits beside it
        self.assertTrue(r["bills"][0]["title"].startswith("Businesses: charitable organizations; rebuttable"))
        self.assertTrue(r["bills"][-1]["title"].endswith("notices to credit union members of certain mergers; modify requirements for"))

    def test_northern_marianas(self):
        self.assertEqual(main.parse_mp_upcoming((RAW / "mp_home.html").read_text()), ["9486"])
        r = main.parse_mp_event((RAW / "mp_event_9486.html").read_text(), "9486")
        self.assertEqual(r["committee"], "House Standing Committee on Judiciary & Governmental Operations")
        self.assertEqual((r["scheduled_iso"], r["chamber"]), ("2026-11-30T09:00:00", "house"))
        self.assertTrue(r["details_url"].endswith("JGO%20Committee%2011302026.pdf"))   # its Notice & Agenda
        self.assertIsNone(main.parse_mp_event("<p>11/9/2026 House Seventh Day, Fourth Regular Session "
                                              "Time: 1:30 p.m. Location: House Chamber Close this Window</p>", "1"))

    def test_north_carolina(self):
        rows = main.parse_nc_calendar((RAW / "nc_calendar.html").read_text())
        self.assertEqual([r["id"] for r in rows], ["nc-cal-134383", "nc-cal-134384", "nc-cal-134385"])   # no floor sessions
        self.assertEqual((rows[0]["committee"], rows[0]["scheduled_iso"], rows[0]["location"]),
                         ("Blue Ribbon Commission on Public Education", "2026-12-14T10:00:00",
                          "Friday Institute for Educational Innovation"))
        self.assertEqual(rows[0]["details_url"], "https://www.ncleg.gov/LegislativeCalendarEvent/134383")

    def test_each_bill_once_with_its_description(self):
        h = main.tidy_bills({"title": "Senate amendment to H.R. 2347 – Bipartisan American Affordability and Jobs Act of 2026; "
                                      "H.R. 11142 – Stop Insider Trading Act; Oversight of the FBI",
                             "bills": [{"id": "HR2347"}, {"id": "HR11142"}, {"id": "HR11142", "url": "u"}]})
        self.assertEqual(h["title"], "Oversight of the FBI")
        self.assertEqual([(b["id"], b["title"]) for b in h["bills"]],
                         [("HR2347", "Bipartisan American Affordability and Jobs Act of 2026 (Senate amendment)"),
                          ("HR11142", "Stop Insider Trading Act")])
        self.assertEqual(h["bills"][1]["url"], "u")                  # the repeat's link is kept
        s = main.tidy_bills({"title": "Open Business Meeting: Business meeting to consider S.5289, to protect the right to the "
                                      "free exercise of religion, Gregory Todd Butler, of Mississippi, to be United States "
                                      "Circuit Judge for the Fifth Circuit, and S.4103, and H.R.2709, bills to improve the "
                                      "health and resiliency of giant sequoias.",
                             "bills": [{"id": "S5289"}, {"id": "S4103"}, {"id": "HR2709"}]})
        self.assertEqual(s["bills"][0]["title"], "To protect the right to the free exercise of religion")
        self.assertEqual(s["bills"][2]["title"], "Bills to improve the health and resiliency of giant sequoias")
        self.assertNotIn("S.5289", s["title"])
        self.assertIn("Gregory Todd Butler", s["title"])
        g = main.tidy_bills({"title": "Please join me in presenting Resolution No. 238-38 (COR ) – “Relative to recognizing "
                                      "Lucia Eustaquio Garcia McDonald on the celebration of one hundred (100) years.” "
                                      "Please be advised …", "bills": [{"id": "R23838"}]})
        self.assertEqual(g["title"], "Presentation of Resolution No. 238-38")
        self.assertTrue(g["bills"][0]["title"].startswith("Relative to recognizing Lucia"))
        self.assertEqual(main.tidy_bills({"title": "Hearing on SB 5 and broadband", "bills": [{"id": "SB5"}]})["title"],
                         "Hearing on SB 5 and broadband")         # a sentence that only mentions a bill stays

    def test_ohio(self):
        mt = json.dumps(json.loads((RAW / "oh_meetings_house.json").read_text())
                        + json.loads((RAW / "oh_meetings_senate.json").read_text()))
        rows = main.parse_oh_meetings(mt, (RAW / "oh_committees.json").read_text(),
                                      {"hb1018": "Designate Dolly Parton Imagination Library Reading Day"}, "2026-11-28")
        self.assertEqual(len(rows), 40)
        art = rows[0]
        self.assertEqual((art["committee"], art["scheduled_iso"], art["location"]),
                         ("Arts, Athletics, and Tourism", "2026-12-01T16:15:00", "Room 017, Ohio Statehouse, Columbus"))
        self.assertEqual(art["details_url"], "https://www.ohiohouse.gov/committees/arts-athletics-and-tourism/meetings/"
                                             "cmte_h_arts_athletics_tourism_1_2026-12-01-0415_1552")
        self.assertEqual(art["bills"][0], {"id": "HB1018", "slips": None, "title": "Designate Dolly Parton Imagination Library Reading Day",
                                           "url": "https://www.ohiohouse.gov/legislation/136/hb1018"})
        ag = next(r for r in rows if r["committee"] == "Agriculture and Natural Resources")
        self.assertEqual([b["id"] for b in ag["bills"]][:3], ["HCR40", "HB603", "HB733"])   # "Am." / "Sub." dropped
        self.assertTrue(ag["title"].startswith("Confirmation hearings for "))         # appointees, not bills
        self.assertTrue(all(r["details_url"].startswith(("https://www.ohiohouse.gov/committees/",
                                                         "https://www.ohiosenate.gov/committees/")) for r in rows))
        self.assertEqual(main.parse_oh_bill_titles('[{"number":"hb1","short_title":"Enact Ohio Property Protection Act"}]'),
                         {"hb1": "Enact Ohio Property Protection Act"})

    def test_puerto_rico_senate(self):
        self.assertEqual(main.parse_pr_upcoming((RAW / "pr_senado_home.html").read_text()), ["733", "718", "734"])
        r = main.parse_pr_event((RAW / "pr_senado_733.html").read_text(), "733")
        self.assertEqual((r["scheduled_iso"], r["title"], r["timezone"]),
                         ("2026-11-30T10:30:00", "Public hearing (Vista Pública)", "America/Puerto_Rico"))
        self.assertEqual(r["location"], "Salón Leopoldo Figueroa Carreras, El Capitolio, San Juan")
        self.assertEqual(r["bills"][0]["id"], "RS429")
        self.assertTrue(r["bills"][0]["title"].startswith("Para ordenar a la Comisión de Relaciones Federales"))
        self.assertLessEqual(len(r["bills"][0]["title"]), 221)
        self.assertEqual(r["details_url"], "https://senado.pr.gov/calendariolegislativo?id=733")

    def test_comment_deadline_comes_first_in_the_feed(self):
        import xml.etree.ElementTree as ET
        ch = ET.Element("channel")
        h = {"id": "chi-1", "jurisdiction": "chi", "committee": "Committee on Finance",
             "scheduled_iso": "2026-11-30T10:30:00", "comment_deadline": "2026-11-27T10:30:00", "bills": []}
        main._add_item(ch, h, "Chicago", "Sun, 29 Nov 2026 12:00:00 -0600")
        title = ch.find("item/title").text
        self.assertIn("Comments due Nov 27, 2026, 10:30 AM; hearing Nov 30, 2026, 10:30 AM", title)
        self.assertLess(title.index("Comments due"), title.index("hearing"))

    def test_dead_link_falls_back_to_the_calendar(self):
        from datetime import datetime, timezone
        dead = "https://apps.legislature.ky.gov/CommitteeDocuments/45764/12-1-26%20Agenda.pdf"
        rows = [{"jurisdiction": "ky", "scheduled_iso": "2026-12-01T13:00:00", "details_url": dead},
                {"jurisdiction": "ky", "scheduled_iso": "2026-12-02T10:00:00", "details_url": "https://ok.example/a.pdf"},
                {"jurisdiction": "ar", "scheduled_iso": "2026-12-01T10:00:00", "details_url": "https://gone.example/b.pdf"},
                {"jurisdiction": "ar", "scheduled_iso": "2026-12-03T10:00:00", "details_url": None,
                 "calendar_url": "https://www.arkleg.state.ar.us/Calendars/Meetings"}]
        n = main.drop_dead_links(rows, datetime(2026, 11, 29, tzinfo=timezone.utc),
                                 gone=lambda u: u in (dead, "https://gone.example/b.pdf"))
        self.assertEqual(n, 2)
        self.assertIsNone(rows[0]["details_url"])
        self.assertEqual(rows[0]["calendar_url"], "https://apps.legislature.ky.gov/legislativecalendar")   # PLACE_CALENDARS
        self.assertEqual(rows[1]["details_url"], "https://ok.example/a.pdf")
        self.assertEqual(rows[2]["calendar_url"], "https://www.arkleg.state.ar.us/Calendars/Meetings")     # its place's own

    def test_a_downloads_page_is_not_a_calendar(self):
        from datetime import datetime, timezone
        rows = [{"jurisdiction": "nj", "scheduled_iso": "2026-12-01T10:00:00", "details_url": None,
                 "calendar_url": "http://www.njleg.state.nj.us/downloads.asp"}]
        main.drop_dead_links(rows, datetime(2026, 11, 29, tzinfo=timezone.utc), gone=lambda u: False)
        self.assertEqual(rows[0]["calendar_url"], "https://www.njleg.state.nj.us/legislative-calendar")
        rec = {"jurisdiction": "nj", "scheduled_iso": "2026-12-01T10:00:00", "_links": ["http://www.njleg.state.nj.us/downloads.asp"]}
        main._set_os_link(rec)
        self.assertEqual(rec["calendar_url"], "https://www.njleg.state.nj.us/legislative-calendar")
        self.assertEqual(main.calendar_for("va", "https://lis.virginia.gov/schedule"), "https://lis.virginia.gov/schedule")

    def test_page_data_split_by_place(self):
        import tempfile
        doc = {"generated_at": "2026-11-29T02:40:00Z", "source": "x", "jurisdictions": [{"code": "oh"}],
               "hearings": [
                   {"id": "oh-1", "jurisdiction": "oh", "scheduled_iso": "2026-12-01T10:30:00", "timezone": "America/New_York",
                    "status": "scheduled", "witness_slip_url": None},
                   {"id": "oh-2", "jurisdiction": "oh", "scheduled_iso": "2026-12-02T09:00:00", "timezone": "America/New_York",
                    "status": "canceled", "witness_slip_url": "https://x"},
                   {"id": "us-1", "jurisdiction": "us", "scheduled_iso": "2026-12-05T00:00:00", "timezone": None,
                    "status": "open", "witness_slip_url": "https://r", "category": "paperwork"}]}
        index, files = main.place_data(doc)
        self.assertEqual(index["summary"]["oh"], {"tz": "America/New_York", "h": [["2026-12-01", 0], ["2026-12-02", 1]]})
        self.assertEqual(index["summary"]["us"]["h"], [["2026-12-05", 2 | 4]])      # open for comment, a notice
        self.assertEqual([h["id"] for h in files["oh"]["hearings"]], ["oh-1", "oh-2"])
        self.assertEqual(index["jurisdictions"][0], {"code": "oh"})
        codes = [j["code"] for j in index["jurisdictions"]]                       # every place we read, hearings or not
        self.assertTrue({"usa", "cle", "sea"} <= set(codes) and codes.count("oh") == 1)
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "tx.json").write_text("{}")                                   # a place with nothing left
            self.assertEqual(main.write_place_data(doc, d), 2)
            self.assertEqual(sorted(p.name for p in Path(d).glob("*.json")),
                             ["index.json", "oh.json", "search.json", "us.json"])
            more = dict(doc["hearings"][2], id="us-2", details_url="https://fr2")   # not on the page
            main.write_place_data(doc, d, [doc["hearings"][2], more])
            fed = json.loads((Path(d) / "search-federal.json").read_text())["rows"]
            self.assertEqual([(r["i"], r.get("f")) for r in fed], [("us-1", None), ("us-2", 1)])
            self.assertEqual([r["p"] for r in json.loads((Path(d) / "search.json").read_text())["rows"]].count("us"), 1)

    def test_legistar_leaves_out_other_boards(self):
        ev = json.dumps([{"EventId": 1, "EventDate": "2027-01-14T00:00:00", "EventTime": "10:00 AM", "EventBodyName": "Boston School Committee"},
                         {"EventId": 2, "EventDate": "2027-01-15T00:00:00", "EventTime": "12:00 PM", "EventBodyName": "City Council",
                          "EventLocation": "Iannella Chamber"}])
        recs = main.parse_legistar_events(ev, "bos")
        self.assertEqual([r["id"] for r in recs], ["bos-lg-2"])
        self.assertEqual(recs[0]["location"], "Iannella Chamber, Boston City Hall, 1 City Hall Square")
        self.assertEqual(len(main.parse_legistar_events(ev, "sea")), 2)        # Seattle's calendar is only the council's
        # Council bodies only, by an "only" list (Milwaukee, Kansas City) or a "skip" pattern (Dallas).
        self.assertTrue(main.legistar_wanted("mke", "FINANCE & PERSONNEL COMMITTEE"))
        self.assertFalse(main.legistar_wanted("mke", "BRONZEVILLE ADVISORY COMMITTEE"))
        self.assertTrue(main.legistar_wanted("kc", "Council"))
        self.assertFalse(main.legistar_wanted("kc", "Risk Management Committee"))
        self.assertTrue(main.legistar_wanted("dal", "Housing and Homelessness Solutions Committee"))
        self.assertFalse(main.legistar_wanted("dal", "Citizen Homelessness Commission"))
        self.assertTrue(main.legistar_wanted("cle", "City Council"))                # no list: everything

    def test_vermont_committee_agendas(self):
        self.assertEqual(main.parse_vt_committees((RAW / "vt_meetings.html").read_text(), 2028)[:2],
                         [("8", "Agriculture, Food Resiliency, & Forestry"), ("9", "Appropriations")])
        name, room, sid = main.parse_vt_history_page((RAW / "vt_meeting_history.html").read_text())
        self.assertEqual((name, room, sid), ("House Committee on Appropriations", "Room 9", "9"))
        recs = main.parse_vt_history((RAW / "vt_history_appropriations.json").read_text(), 2026, "9", name, room, "2025-01-01")
        self.assertEqual(len(recs), 1)                       # Jan 8 was only the floor, lunch and adjourning
        r = recs[0]
        self.assertEqual((r["id"], r["chamber"], r["scheduled_iso"], r["location"]), ("vt-2026-9-169", "lower", "2025-01-10T10:45:00", "Room 9"))
        self.assertEqual(r["title"], "Committee Organization; Joint Fiscal Office Introduction; Budget Discussion")
        self.assertEqual(r["bills"], [{"id": "H141", "slips": None, "title": "An act relating to fiscal year 2025 budget adjustments",
                                       "url": "https://legislature.vermont.gov/bill/status/2026/H.141"}])
        self.assertEqual(r["details_url"], "https://legislature.vermont.gov/committee/meeting-detail/2026/9/169")
        self.assertEqual(main.parse_vt_history((RAW / "vt_history_appropriations.json").read_text(), 2026, "9", name, room, "2025-02-01"), [])
        self.assertEqual(main.parse_vt_history("not json", 2026, "9", name, room, "2025-01-01"), [])

    def test_each_meeting_gets_its_own_link(self):
        al = main.parse_al_meetings((RAW / "al_meetings.json").read_text())
        self.assertIn(("2026-12-29T11:00:00", "Jefferson County House Standing Committee Meeting", "https://alaleg.gov/schedule/2929"), al)
        sd = main.parse_sd_schedule((RAW / "sd_schedule.json").read_text())
        self.assertIn(("2026-12-28T14:00:00", "South Dakota-Ireland Trade Commission", "https://sdlegislature.gov/api/Documents/311398.html"), sd)
        gu = main.parse_gu_calendar((RAW / "gu_calendar.ics").read_text())
        self.assertEqual(gu[0][:2], ("2026-12-28T10:00:00", "SESSION – Speaker Frank F. Blas Jr."))
        self.assertEqual(gu[0][2], "https://drive.google.com/open?id=1LIPZ0dFdfpdSdXcXAAr8ARiJr1FM-pW7")       # its agenda PDF
        self.assertEqual(gu[1][2], "https://calendar.google.com/calendar/event?eid="
                         "N3VxNWpkb25qN3YwZHBmOGdhMjM5ZHIwNzEgd2VibWFzdGVyQGd1YW1sZWdpc2xhdHVyZS5jb20")      # its own event page
        rows = [{"jurisdiction": "al", "committee": "Jefferson County House Standing Committee", "scheduled_iso": "2026-12-29T11:00:00",
                 "calendar_url": "https://alaleg.gov/schedule/meetings"},
                {"jurisdiction": "al", "committee": "Something Else", "scheduled_iso": "2026-12-29T11:00:00",
                 "calendar_url": "https://alaleg.gov/schedule/meetings"}]
        self.assertEqual(main.match_own_links(rows, "al", al), 1)
        self.assertEqual((rows[0]["details_url"], "calendar_url" in rows[0]), ("https://alaleg.gov/schedule/2929", False))
        self.assertNotIn("details_url", rows[1])                                    # never matched on the time alone
        # Link rules: a meeting's own path counts; a board's front page and a committee profile don't.
        self.assertTrue(main.specific_link("https://commonwealthcalendar.virginia.gov/Event/Details/79315"))
        self.assertTrue(main.specific_link("https://alaleg.gov/schedule/2929"))
        self.assertFalse(main.specific_link("https://go.boarddocs.com/va/vbwd/Board.nsf/Public"))
        self.assertFalse(main.specific_link("https://sdlegislature.gov/Interim/Committee/521/Detail"))
        self.assertFalse(main.specific_link("https://alaleg.gov/schedule/meetings"))

    def test_repeats_and_empty_entries_left_out(self):
        rows = [{"id": "a", "jurisdiction": "ia", "committee": "Administrative Rules Review Committee", "scheduled_iso": "2027-01-12T15:00:00"},
                {"id": "b", "jurisdiction": "ia", "committee": "Administrative Rules Review Committee", "scheduled_iso": "2027-01-12T15:00:00",
                 "details_url": "https://x/agenda.pdf"},
                {"id": "c", "jurisdiction": "mn", "committee": "Senate", "title": "", "scheduled_iso": "2026-12-31T08:00:00",
                 "calendar_url": "https://www.senate.mn/x"},
                {"id": "d", "jurisdiction": "mn", "committee": "Senate", "title": "The Senate will be in Session", "scheduled_iso": "2027-01-12T12:00:00"},
                {"id": "e", "jurisdiction": "us", "committee": "EPA", "scheduled_iso": "2027-01-12T00:00:00"},
                {"id": "f", "jurisdiction": "us", "committee": "EPA", "scheduled_iso": "2027-01-12T00:00:00"}]
        self.assertEqual(sorted(h["id"] for h in main.drop_empty_and_repeats(rows)), ["b", "d", "e", "f"])
        az = [{"id": "ev", "jurisdiction": "az", "committee": "Arizona Beverage Day", "scheduled_iso": "2027-02-01T09:00:00",
               "calendar_url": "https://www.azleg.gov/Alis-Today/"},
              {"id": "cm", "jurisdiction": "az", "committee": "Joint Appropriations", "scheduled_iso": "2027-02-01T09:00:00",
               "details_url": "https://www.azleg.gov/agendas/0610012139130.docx.htm"}]
        self.assertEqual([h["id"] for h in main.drop_empty_and_repeats(az)], ["cm"])     # Capitol events out, committees stay

    def test_topics(self):
        c = main.compile_topics()
        self.assertEqual(main.hearing_topics({"committee": "Joint Committee on Housing", "title": "", "bills": []}, c), ["housing"])
        h = {"committee": "Appropriations", "title": "School funding",
             "bills": [{"id": "HB1", "govbot_tags": ["transportation"], "title": "x"}]}
        self.assertEqual(main.hearing_topics(h, c), ["education", "budget & taxes", "transportation"])
        self.assertEqual(main.hearing_topics({"committee": "Rules", "title": "Rent-a-car rules? No: rental", "bills": []}, c),
                         ["housing", "rules & ethics"])
        # What kind of meeting it is, when it isn't a policy topic.
        self.assertEqual(main.hearing_topics({"committee": "Senate", "title": "", "bills": []}, c), ["floor sessions"])
        self.assertEqual(main.hearing_topics({"committee": "Legislative Day", "title": "", "bills": []}, c), ["floor sessions"])
        self.assertEqual(main.hearing_topics({"committee": "JAG's Legislative Day", "title": "", "bills": []}, c), ["capitol events"])
        self.assertEqual(main.hearing_topics({"committee": "LGBTQIA+ Caucus", "title": "", "bills": []}, c), ["lgbtq", "caucuses"])
        self.assertEqual(main.hearing_topics({"committee": "House Finance", "title": "", "bills": []}, c), ["budget & taxes"])
        self.assertEqual(main.hearing_topics({"committee": "Parenting Caucus", "title": "", "bills": []}, c), ["caucuses"])   # whole words: not "rent"
        self.assertEqual(main.hearing_topics({"committee": "House Human Services & Homelessness", "title": "", "bills": []}, c),
                         ["health care", "housing"])                                 # -ness ending; a committee-name word
        self.assertEqual(main.hearing_topics({"committee": "House Finance", "title": "", "bills": []}, c), ["budget & taxes"])
        self.assertEqual(main.hearing_topics({"committee": "Rules", "title": "Finance update", "bills": []}, c), ["rules & ethics"])   # committee words (Finance): the name only
        rows = [{"id": "a", "jurisdiction": "oh", "scheduled_iso": "2026-12-01T10:00:00", "timezone": None, "status": "scheduled",
                 "witness_slip_url": None, "committee": "Housing", "bills": []},
                {"id": "b", "jurisdiction": "oh", "scheduled_iso": "2026-12-02T10:00:00", "timezone": None, "status": "scheduled",
                 "witness_slip_url": None, "committee": "Interim Study", "bills": []}]
        self.assertEqual(main.add_topics(rows, c), 1)
        index, _ = main.place_data({"hearings": rows})
        i = index["topics"].index("housing")
        self.assertEqual(index["summary"]["oh"]["h"], [["2026-12-01", 0, [i]], ["2026-12-02", 0]])
        self.assertNotIn("topics", main._archive_record(rows[0]))                  # worked out again every run

    def test_search_index(self):
        self.assertEqual(main.fold("U.S. Senate: Café—H.B. 1234"), "us senate cafe hb 1234")
        self.assertEqual(main.fold_words("HB1234 housing", "Housing B26-0259"), "hb1234 1234 housing b26 26 0259")
        doc = {"generated_at": "2026-12-08T00:00:00Z",
               "jurisdictions": [{"code": "il", "name": "Illinois"}, {"code": "us", "name": "USA (Federal)"},
                                 {"code": "chi", "name": "Chicago City Council"}],
               "hearings": [
                   {"id": "il-1", "jurisdiction": "il", "committee": "Housing", "title": "Subject matter: rent",
                    "scheduled_iso": "2026-12-09T10:00:00", "scheduled_display": "x", "timezone": "America/Chicago",
                    "location": "Room 114, Capitol", "status": "scheduled", "witness_slip_url": "https://slip",
                    "bills": [{"id": "HB 1234", "title": "LANDLORD-TENANT", "govbot_title": "Tenant Protections",
                               "govbot_tags": ["housing"], "url": "https://b"}], "details_url": "https://d"},
                   {"id": "chi-1", "jurisdiction": "chi", "committee": "Finance", "title": "", "status": "canceled",
                    "scheduled_iso": "2026-12-10", "scheduled_display": "Dec 10, 2026 (time not posted)",
                    "timezone": "America/Chicago", "location": "", "bills": [], "witness_slip_url": None,
                    "comment_deadline": "2026-12-09T17:00:00"},
                   {"id": "us-2026-1", "jurisdiction": "us", "committee": "EPA", "title": "Clean water rule",
                    "scheduled_iso": "2026-12-15", "scheduled_display": "Comments due Dec 15, 2026", "timezone": None,
                    "status": "open", "witness_slip_url": "https://reg", "location": "Online",
                    "bills": [{"id": "2026-1", "title": "Clean water rule", "url": "https://fr"}]}]}
        ix = main.search_index(doc)
        self.assertEqual(ix["places"], {"chi": {"n": "Chicago City Council", "k": "local", "h": "chicago city council chi",
                                                "z": "America/Chicago"},
                                        "il": {"n": "Illinois", "k": "state", "h": "illinois il", "z": "America/Chicago"},
                                        "us": {"n": "USA (Federal)", "k": "federal", "h": "usa federal us"}})
        il, chi, us = ix["rows"]
        self.assertEqual(il, {"p": "il", "i": "il-1", "d": "2026-12-09T10:00:00", "w": "Wed Dec 9 · 10:00 AM CST",
                              "c": "Housing", "s": "Subject matter: rent", "l": "Room 114, Capitol",
                              "b": [["HB 1234", "Tenant Protections"]], "h": "housing hb 1234 hb1234",
                              "t": "subject matter rent room 114 capitol tenant protections", "o": 1, "u": "https://d"})
        self.assertEqual((chi["w"], chi.get("x"), chi.get("o"), chi["k"]), ("Thu Dec 10", 1, None, "2026-12-09T17:00:00"))
        self.assertEqual((us["w"], us["b"], us["o"]), ("Comments due Tue Dec 15", [["2026-1", ""]], 1))
        self.assertNotIn("z", us)
        # Every open federal comment period is searchable, not only the few the page lists:
        # one it doesn't list opens its own page (f), a paperwork review ranks lower (n).
        extra = {"id": "us-2026-9", "jurisdiction": "us", "committee": "DOL", "category": "paperwork",
                 "title": "Agency Information Collection Activities", "scheduled_iso": "2026-12-20",
                 "scheduled_display": "Comments due Dec 20, 2026", "timezone": None, "status": "open",
                 "witness_slip_url": "https://reg9", "details_url": "https://fr9", "location": "Online", "bills": []}
        full = main.search_index(doc, [doc["hearings"][2], extra])
        self.assertEqual([r["i"] for r in full["rows"]], ["il-1", "chi-1", "us-2026-1", "us-2026-9"])
        on_page, off = full["rows"][2], full["rows"][3]
        self.assertNotIn("f", on_page)
        self.assertEqual((off["f"], off["n"], off["u"]), (1, 1, "https://fr9"))
        long = dict(doc["hearings"][0], title="word " * 100)
        self.assertLessEqual(len(main.search_index({"hearings": [long]})["rows"][0]["s"]), main.SEARCH_SUBJECT_MAX)

    def test_legistar_local_governments(self):
        ev = (RAW / "cle_events.json").read_text()
        rows = main.parse_legistar_events(ev, "cle", {3964: (RAW / "cle_eventitems.json").read_text()})
        council = rows[0]
        self.assertEqual((council["id"], council["scheduled_iso"], council["committee"]),
                         ("cle-lg-3964", "2026-11-30T19:00:00", "City Council"))
        self.assertEqual(council["location"], "Council Chambers, Cleveland City Hall, 601 Lakeside Ave E")
        self.assertEqual(council["title"], "")                                  # only broadcast boilerplate
        self.assertEqual(council["bills"][0]["id"], "1516-2026")
        self.assertTrue(council["bills"][0]["title"].startswith("AN EMERGENCY ORDINANCE To amend Section 143.02"))
        self.assertTrue(council["bills"][0]["url"].startswith("https://cityofcleveland.legistar.com/LegislationDetail.aspx?ID=37929&GUID="))
        self.assertTrue(council["details_url"].startswith("https://cityofcleveland.legistar.com/MeetingDetail.aspx"))
        health = rows[1]
        self.assertTrue(health["title"].startswith("The Health, Human Resources and the Arts Committee will have an Operational Review Hearing"))
        self.assertNotIn("broadcast", health["title"])
        self.assertEqual(main.legistar_subject("Issued on: 11/9/2026"), "")
        notice = json.dumps([{"EventItemAgendaSequence": 1, "EventItemMatterFile": "Item-1310", "EventItemMatterType": "Item",
                              "EventItemTitle": "Health Committee Notice 11/30/2026"}])
        self.assertEqual(main.parse_legistar_items(notice, "cityofcleveland"), [])   # a meeting notice isn't a bill
        cook = main.parse_legistar_events((RAW / "cook_events.json").read_text(), "cook")
        self.assertEqual([(r["committee"], r["scheduled_iso"]) for r in cook],
                         [("Zoning Board of Appeals", "2026-12-02T11:00:00"),
                          ("Cook County Juvenile Temporary Detention Center Advisory Board", "2026-12-02T12:00:00")])

    def test_chicago_school_and_transit_boards(self):
        self.assertEqual(main.parse_cps_list((RAW / "cps_committees.html").read_text()),
                         ["/committees/details/5486", "/committees/details/5487", "/committees/details/5488"])
        c = main.parse_cps_meeting((RAW / "cps_committee_5486.html").read_text(), "/committees/details/5486")
        self.assertEqual((c["committee"], c["scheduled_iso"], c["location"]),
                         ("Board of Education: Student Success Committee", "2026-12-03T10:30:00",
                          "CPS Loop Office, 42 W. Madison Street, Chicago, IL 60602"))
        self.assertEqual(c["title"], "Sign up to speak from Tuesday, December 1 at 10:30 a.m. until Wednesday, "
                                     "December 2 at 10:30 a.m.; a lottery then picks the speakers")
        self.assertEqual(c["details_url"], "https://www.cpsboe.org/committees/details/5486")
        b = main.parse_cps_meeting((RAW / "cps_meeting_4463.html").read_text(), "/meetings/details/4463")
        self.assertEqual((b["committee"], b["scheduled_iso"]), ("Chicago Board of Education", "2026-12-17T10:30:00"))
        rows = main.parse_cta_notices((RAW / "cta_notices.html").read_text(), "2026-11-01")
        board = [r for r in rows if r["committee"] == "Chicago Transit Board"]
        self.assertEqual(len(board), 1)                                   # the reschedule notice folds into it
        self.assertEqual(board[0]["scheduled_iso"], "2026-11-16T08:30:00")
        self.assertTrue(board[0]["details_url"].endswith("November_2026-_Regular_Board_-_Final.pdf?44665"))
        self.assertEqual(main.parse_cta_notices((RAW / "cta_notices.html").read_text(), "2026-12-01"), [])
        dates = main.parse_cta_board_dates((RAW / "cta_board.html").read_text(), "2026-11-20")
        self.assertEqual([(d["scheduled_iso"], d["calendar_url"]) for d in dates],
                         [("2026-12-09T00:00:00", "https://www.transitchicago.com/board/")])   # no time posted yet

    def test_csv_export_is_a_feed(self):
        self.assertTrue(main.is_feed("https://www.ndlegis.gov/legend/committee/hearings/public-schedule/?export=csv"))


class ReadableHearings(unittest.TestCase):
    """Names and rooms that say what they are."""

    def test_shouting_names_read_normally_acronyms_kept(self):
        self.assertEqual(main.readable("INTERIM JOINT COMMITTEE ON TRANSPORTATION"), "Interim Joint Committee on Transportation")
        self.assertEqual(main.readable("ALC-GAME & FISH/STATE POLICE"), "ALC-Game & Fish/State Police")
        self.assertEqual(main.readable("ARKANSAS LEGISLATIVE COUNCIL (ALC)"), "Arkansas Legislative Council (ALC)")
        self.assertEqual(main.readable("Senate Law & Justice"), "Senate Law & Justice")      # mixed case untouched

    def test_rooms(self):
        self.assertEqual(main.tidy_place("329 VIA VIDEOCONFERENCE", "hi"),
                         ("Room 329, Hawaii State Capitol, Honolulu · also by videoconference", False))
        self.assertEqual(main.tidy_place("Annex Room 154 Canceled!", "ky"), ("Annex Room 154", True))

    def test_hawaii_joint_hearing_says_what_it_is(self):
        ev = {"name": "CPC-JUD-TRN", "start_date": "2026-12-02T20:00:00+00:00", "status": "confirmed",
              "participants": [{"name": "CPC-JUD-TRN", "note": "host"}],
              "location": {"name": "329 VIA VIDEOCONFERENCE"},
              "documents": [{"note": "HEARING_CPC-JUD-TRN_12-02-26_INFO",
                             "links": [{"url": "/sessions/session2026/hearingnotices/HEARING_CPC-JUD-TRN_12-02-26_INFO_.HTM"}]}],
              "sources": [{"url": "https://www.capitol.hawaii.gov/session/upcominghearingsfiltered.aspx"}]}
        h = main.parse_os_event(json.dumps(ev), "hi")
        self.assertEqual(h["committee"], "Joint hearing of committees CPC, JUD and TRN")
        self.assertTrue(h["title"].startswith("Informational briefing"))
        self.assertEqual(h["scheduled_iso"], "2026-12-02T10:00:00")     # Honolulu time


class AgendaSubjects(unittest.TestCase):
    """What a meeting is about, read from its own agenda (real agendas, Nov 2026)."""
    A = RAW / "agendas"

    def subj(self, name):
        return main.parse_agenda_subject((self.A / f"{name}.txt").read_text())

    def test_topics_not_routine(self):
        va, _ = self.subj("va")
        self.assertIn("Shared Energy Managers Program for Public Schools", va)
        self.assertNotIn("Roll Call", va)
        ar, _ = self.subj("ar")
        self.assertTrue(ar.startswith("Consideration for Adoption of Interim Study Proposals (ISP)"))
        self.assertNotIn("Minutes", ar)
        self.assertNotIn("[Exhibit", ar)
        sc, _ = self.subj("sc")
        self.assertIn("EIA Reports", sc)                       # acronyms kept
        self.assertNotIn("Approval", sc)

    def test_lettered_topics_numbered_speakers(self):
        # Arkansas: A. B. C. are the topics, 1. 2. 3. under them are who presents.
        t, _ = self.subj("ar_transport")
        self.assertTrue(t.startswith("Presentation on the Arkansas Electronic Vehicle Registration (EVR) Project"))
        self.assertIn("Discussion of Use of Dyed Diesel Fuel", t)
        self.assertNotIn("Hudson", t)

    def test_speaker_lines_are_not_topics(self):
        for t in ("Jim Hudson, Secretary, Arkansas Department of Finance and Administration (DFA)",
                  "Mark Lambert, Director of State Affairs, Arkansas Farm Bureau",
                  "Dr. Jane Q. Roe, Deputy Commissioner, Health"):
            self.assertTrue(main.AGENDA_SPEAKER.match(t), t)
        for t in ("Presentation by Arkansas Farm Bureau", "Briefing for the Department of Natural Resources",
                  "Nomination of The Honorable Luis M. Matos, Associate Justice"):
            self.assertFalse(main.AGENDA_SPEAKER.match(t), t)
        self.assertEqual(self.subj("ar_agri")[0], "Presentation by Arkansas Farm Bureau")

    def test_other_layouts(self):
        ri, _ = self.subj("ri")                                  # "SCHEDULED FOR ADVICE AND CONSENT"
        self.assertTrue(ri.startswith("Nomination of The Honorable Luis M. Matos"))
        co, _ = self.subj("co")                                  # Colorado's "Hearing Item" labels
        self.assertTrue(co.startswith("Briefing for the Department of Natural Resources"))
        self.assertEqual(self.subj("az"), ("Review and Adoption of Committee Recommendations", True))

    def test_no_agenda_heading_means_nothing(self):
        self.assertEqual(self.subj("ga"), ("", False))           # a memo, not an agenda

    def test_cached_and_only_for_meetings_without_a_subject(self):
        import tempfile, shutil
        tmp = Path(tempfile.mkdtemp())
        try:
            now = main.datetime(2026, 11, 28, tzinfo=main.timezone.utc)
            hs = [{"id": "a", "jurisdiction": "va", "title": "", "scheduled_iso": "2026-11-30T12:00:00",
                   "details_url": "https://x.gov/a.pdf"},
                  {"id": "b", "jurisdiction": "va", "title": "Has one", "scheduled_iso": "2026-11-30T12:00:00",
                   "details_url": "https://x.gov/b.pdf"}]
            reads = []
            read = lambda u: reads.append(u) or (self.A / "va.txt").read_text()
            self.assertEqual(main.add_agenda_subjects(hs, tmp, now, read), 1)
            self.assertTrue(hs[0]["title"].startswith("On the agenda: Policy Considerations"))
            self.assertEqual(hs[1]["title"], "Has one")
            hs[0]["title"] = ""
            main.add_agenda_subjects(hs, tmp, now, read)          # the second run uses the cache
            self.assertEqual(reads, ["https://x.gov/a.pdf"])
        finally:
            shutil.rmtree(tmp)


class CongressHearings(unittest.TestCase):
    """Real senate.gov and docs.house.gov files (Nov 2026)."""

    def test_senate_schedule(self):
        hs = main.parse_senate_hearings((RAW / "senate_hearings.xml").read_text())
        self.assertEqual(len(hs), 17)                 # the "No committee hearings" row is skipped
        jud = next(h for h in hs if h["id"] == "usa-senate-338905")
        self.assertEqual(jud["committee"], "Senate Judiciary")
        self.assertEqual(jud["scheduled_iso"], "2026-12-01T10:15:00")
        self.assertEqual(jud["bills"], [{"id": "S5289", "slips": None,
                                         "url": "https://www.congress.gov/bill/119th-congress/senate-bill/5289"}])
        self.assertTrue(all(REQUIRED <= set(h) for h in hs))
        self.assertEqual(main.parse_senate_hearings("not xml"), [])

    def test_house_week_lists_meetings_once(self):
        ids = main.parse_house_week((RAW / "house_week.html").read_text())
        self.assertEqual(ids[:2], ["118863", "119601"])
        self.assertEqual(len(ids), len(set(ids)))

    def test_house_meeting_bills_from_its_documents(self):
        h = main.parse_house_meeting((RAW / "house_meeting_118863.xml").read_text(), "118863")
        self.assertEqual(h["committee"], "House Committee on Rules")
        self.assertEqual([b["id"] for b in h["bills"]], ["HR2347", "HR11142", "HR3495", "HR5267"])
        self.assertEqual(h["location"], "H-313 · U.S. Capitol · Washington, DC")
        self.assertEqual(h["details_url"], main.HOUSE_EVENT.format("118863"))

    def test_house_subcommittee_names_its_parent(self):
        h = main.parse_house_meeting((RAW / "house_meeting_119601.xml").read_text(), "119601")
        self.assertTrue(h["committee"].startswith("House Committee on the Judiciary · Subcommittee on Courts"))
        self.assertIn("Rayburn House Office Building", h["location"])
        self.assertIsNone(main.parse_house_meeting("<x/>", "1"))

    def test_congress_number(self):
        self.assertEqual(main.congress_number("2026-12-01"), 119)
        self.assertEqual(main.congress_number("2027-01-02"), 119)
        self.assertEqual(main.congress_number("2027-01-03"), 120)


class HearingLinks(unittest.TestCase):
    """Every hearing links to its own official page or agenda, never a calendar or list."""

    def test_calendar_and_list_pages_are_never_a_hearing_link(self):
        for u in ("https://lis.virginia.gov/schedule", "https://www.azleg.gov/Alis-Today/",
                  "http://www.njleg.state.nj.us/downloads.asp",
                  "https://apps.legislature.ky.gov/legislativecalendar",
                  "https://www.scstatehouse.gov/meetings.php?chamber=H",
                  "https://mnsenate.granicus.com/ViewSearchResults.php?view_id=1",
                  "https://www.senate.mn/committees/committee_bio.php?ls=94&cmte_id=1"):
            self.assertFalse(main.specific_link(u), u)
        for u in ("https://www.wyoleg.gov/Calendar/20261101/Meeting?type=committee&id=15126",
                  "https://www.leg.mn.gov/cal?type=single&mtgid=c_2341",
                  "https://www.legmt.gov/event/legislative-council-15/"):
            self.assertTrue(main.specific_link(u), u)
        self.assertFalse(main.specific_link("https://x.gov/meeting/1", shared={"https://x.gov/meeting/1"}))

    def test_each_place_links_the_meetings_own_page_or_agenda(self):
        hs, _ = main.load_os_events(OpenStatesMeetings.OS, ["ky", "nj", "va"])
        got = {h["jurisdiction"]: h.get("details_url") for h in hs}
        self.assertEqual(got["va"], "https://lis.blob.core.windows.net/files/1232213.PDF")   # its agenda
        self.assertIn("/live-proceedings/", got["nj"])                                     # its meeting page
        self.assertTrue(got["ky"].endswith("12-1-26%20Agenda.pdf"))                         # its dated agenda

    def test_data_feeds_are_never_links(self):
        rec = {"scheduled_iso": "2026-12-01T11:00:00",
               "_links": ["https://www.cga.ct.gov/basin/api/v1/calendar-events/?comm_code=HSG",
                          "http://www.cga.ct.gov/basin/fullcalendar/commevents.php?comm_code=PH"]}
        main._set_os_link(rec)
        self.assertNotIn("calendar_url", rec)
        self.assertFalse(main.has_official_link({"calendar_url": "http://www.cga.ct.gov/basin/fullcalendar/commevents.php?comm_code=PH"}))
        self.assertTrue(main.is_feed("https://api.oregonlegislature.gov/odata/odataservice.svc/CommitteeMeetings"))
        self.assertFalse(main.is_feed("https://olis.oregonlegislature.gov/liz/2025I1/Downloads/CommitteeAgenda/JTFBE/2026-11-30-13-00"))
        self.assertFalse(main.is_feed("https://www.legis.ga.gov/api/document/agendas/house/Appropriations%20Meeting%2012-17-26.pdf"))

    def test_no_page_of_its_own_keeps_its_source_calendar(self):
        rec = {"scheduled_iso": "2026-12-02T10:00:00", "_links": ["https://lis.virginia.gov/schedule"]}
        main._set_os_link(rec)
        self.assertNotIn("details_url", rec)
        self.assertEqual(rec["calendar_url"], "https://lis.virginia.gov/schedule")

    def test_senate_links_its_hearing_page_or_nothing(self):
        hs = main.parse_senate_hearings((RAW / "senate_hearings.xml").read_text())
        links = [h.get("details_url") for h in hs]
        self.assertNotIn("https://www.senate.gov/committees/hearings_meetings.htm", links)
        self.assertTrue(all(u is None or u.startswith("https://www.senate.gov/isvp/") for u in links))


class OpenStatesMeetings(unittest.TestCase):
    """Real meeting files from Open States' events scrapers (Nov 2026), read offline."""
    OS = RAW / "os_events"
    CODES = ["de", "ky", "ms", "mt", "nj", "va", "wy"]

    def load(self):
        return main.load_os_events(self.OS, self.CODES)

    def by(self, code):
        return next(h for h in self.load()[0] if h["jurisdiction"] == code)

    def test_finished_scrapers_and_empty_places(self):
        hearings, ok = self.load()
        # de has a folder but no _ok file: its scraper broke, so it isn't "finished".
        self.assertEqual(ok, {"ky", "ms", "mt", "nj", "va", "wy"})
        for h in hearings:
            self.assertTrue(REQUIRED <= set(h), h["id"])
            self.assertRegex(h["id"], r"^[a-z]{2}-os-[0-9a-f]{12}$")

    def test_utc_becomes_local_time_and_agenda_bills(self):
        h = self.by("mt")                         # 15:00 UTC -> 9 AM in Helena
        self.assertEqual(h["scheduled_iso"], "2026-10-14T09:00:00")
        self.assertEqual(h["timezone"], "America/Denver")
        self.assertEqual([b["id"] for b in h["bills"]], ["HB863"])
        nj = self.by("nj")
        self.assertEqual([b["id"] for b in nj["bills"]], ["A1662", "A5527", "A5611", "S3482"])
        self.assertEqual(nj["chamber"], "house")  # "Assembly ..." committee
        self.assertEqual(nj["title"], "")          # "Meeting of the <committee>" adds nothing

    def test_canceled_and_joint(self):
        h = self.by("ky")
        self.assertEqual(h["status"], "canceled")
        self.assertEqual(h["chamber"], "joint")

    def test_html_and_entities_become_plain_text(self):
        self.assertEqual(self.by("va")["title"], "")   # only "(Agenda) (View Meeting)" links
        wy = self.by("wy")["title"]
        self.assertNotIn("&#", wy)
        self.assertNotIn("<", wy)

    def test_misread_rows_are_dropped(self):
        # Mississippi's scraper named this "meeting" after a time of day ("9:00 am").
        self.assertFalse([h for h in self.load()[0] if h["jurisdiction"] == "ms"])

    def test_ids_are_stable(self):
        self.assertEqual([h["id"] for h in self.load()[0]], [h["id"] for h in self.load()[0]])


class ArchiveAndDownloads(unittest.TestCase):
    """data/ keeps every meeting; a broken scraper's place falls back to it."""

    def setUp(self):
        import tempfile
        self.tmp = Path(tempfile.mkdtemp())
        self.now = main.datetime(2026, 10, 1, tzinfo=main.timezone.utc)
        self.hearings, _ = main.load_os_events(OpenStatesMeetings.OS, ["mt", "nj", "ky"])

    def tearDown(self):
        main.shutil.rmtree(self.tmp)

    def test_archive_is_idempotent_and_keeps_first_seen(self):
        data = self.tmp / "data"
        self.assertEqual(main.archive_hearings(self.hearings, data, {"mt", "nj", "ky"}, self.now), 3)
        later = main.datetime(2026, 10, 2, tzinfo=main.timezone.utc)
        self.assertEqual(main.archive_hearings(self.hearings, data, {"mt", "nj", "ky"}, later), 0)
        rec = json.loads(next((data / "mt").glob("*.json")).read_text())
        self.assertEqual(rec["first_seen"], "2026-10-01T00:00:00Z")

    def test_dropped_upcoming_meeting_is_pruned_only_after_a_finished_run(self):
        data = self.tmp / "data"
        main.archive_hearings(self.hearings, data, {"mt", "nj", "ky"}, self.now)
        rest = [h for h in self.hearings if h["jurisdiction"] != "ky"]
        main.archive_hearings(rest, data, set(), self.now)           # ky's scraper broke
        self.assertEqual(len(list((data / "ky").glob("*.json"))), 1)
        self.assertEqual(len(main.restore_from_archive(data, ["ky"], self.now)), 1)
        main.archive_hearings(rest, data, {"ky"}, self.now)          # ky finished: it's gone
        self.assertEqual(list((data / "ky").glob("*.json")), [])

    def test_saved_meetings_without_any_official_link_are_not_restored(self):
        data = self.tmp / "data"
        h = dict(self.hearings[0]); h.pop("details_url", None); h.pop("calendar_url", None); h["witness_slip_url"] = None
        main.archive_hearings([h], data, set(), self.now)
        self.assertEqual(main.restore_from_archive(data, [h["jurisdiction"]], self.now), [])
        self.assertFalse(main.has_official_link(h))

    def test_status_flags_three_failed_runs(self):
        data = self.tmp / "data"
        for _ in range(2):
            self.assertEqual(main.update_status(data, ["mt", "ky"], {"mt"}, [], self.now), [])
        self.assertEqual(main.update_status(data, ["mt", "ky"], {"mt"}, [], self.now), ["ky"])

    def test_csv_guards_formulas_and_ics_is_valid(self):
        data = self.tmp / "data"
        h = dict(self.hearings[0], title="=HYPERLINK(1)", committee="Health; Human, Services")
        main.archive_hearings([h], data, set(), self.now)
        m = main.write_downloads(data, self.tmp / "dl", {"mt": "Montana", "nj": "New Jersey",
                                                         "ky": "Kentucky"}, self.now)
        code = h["jurisdiction"]
        csv = (self.tmp / "dl" / f"hearings-{code}.csv").read_text(encoding="utf-8")
        self.assertTrue(csv.startswith("\ufeffjurisdiction,"))
        self.assertIn("'=HYPERLINK(1)", csv)
        ics = (self.tmp / "dl" / f"{code}.ics").read_bytes().decode()
        self.assertIn("SUMMARY:Health\\; Human\\, Services", ics)
        self.assertTrue(all(len(l.encode()) <= 75 for l in ics.split("\r\n")))
        self.assertEqual(m["meetings"], 1)


class PlacePages(unittest.TestCase):
    """One plain answer page per place, for search and AI answer engines."""

    def page(self, hearings, p=None):
        p = p or {"code": "va", "name": "Virginia", "participation": "written_testimony",
                  "portal_url": "https://lis.virginia.gov/", "how_to": "Send testimony."}
        return main.place_page(p, hearings, "2026-11-28T04:00:00Z", True)

    def ld(self, page):
        import re
        return json.loads(re.search(r'<script type="application/ld\+json">\n(.*?)\n</script>',
                                    page, re.S).group(1))

    def test_answer_comes_first_and_schema_parses(self):
        h = {"id": "va-os-1", "jurisdiction": "va", "committee": "Energy Commission",
             "title": "", "scheduled_iso": "2026-11-30T12:00:00", "scheduled_display": "",
             "timezone": "America/New_York", "location": "Room 306", "status": "scheduled",
             "bills": [], "details_url": "https://lis.virginia.gov/x", "source": "lis.virginia.gov"}
        page = self.page([h])
        self.assertIn('<p class="lead">To weigh in at a Virginia legislative hearing,', page)
        self.assertEqual([main.a_an(n) for n in ("Illinois", "Ohio", "Arizona", "Utah", "Virginia")],
                         ["an", "an", "an", "a", "a"])
        kinds = [x["@type"] for x in self.ld(page)]
        self.assertEqual(kinds, ["FAQPage", "HowTo", "BreadcrumbList", "ItemList"])
        ev = self.ld(page)[3]["itemListElement"][0]["item"]
        self.assertEqual(ev["startDate"], "2026-11-30T12:00:00-05:00")
        self.assertEqual(ev["url"], "https://lis.virginia.gov/x")

    def test_outside_text_is_escaped(self):
        h = {"id": "va-os-2", "jurisdiction": "va", "committee": "<script>x</script>",
             "title": "</script><b>", "scheduled_iso": "2026-12-01T09:00:00", "timezone": "America/New_York",
             "status": "scheduled", "bills": [], "source": "x"}
        page = self.page([h])
        body = page.split("</head>", 1)[1]
        self.assertNotIn("<script>x", body)
        self.assertIn("&lt;script&gt;x", body)
        self.assertEqual(page.count("</script>"), 1)      # only the JSON-LD block's own end

    def test_no_hearings_still_answers(self):
        page = self.page([])
        self.assertIn("None are posted right now", page)
        self.assertNotIn('"ItemList"', page)

    def test_homepage_seo_markup_is_in_sync(self):
        import subprocess, sys
        r = subprocess.run([sys.executable, str(HERE.parent / "scripts" / "sync_seo.py"), "--check"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout)


class ParticipationDirectory(unittest.TestCase):
    """How-to texts say what to do (no comparisons); participate_url only for real tools."""

    def test_how_to_and_tools(self):
        d = json.loads((HERE.parent / "site" / "participation.json").read_text())
        for j in d["jurisdictions"]:
            if j["code"] != "il":
                self.assertNotRegex(j["how_to"], r"(?i)illinois|like an? |cousin|analogue|stand-in|version of a slip", j["code"])
            if j.get("participate_url"):
                self.assertTrue(j["participate_url"].startswith("https://"), j["code"])
                self.assertNotEqual(j["participation"], "contact_only", j["code"])
        self.assertTrue(d["tips"])


class IncompleteCertificateChain(unittest.TestCase):
    """ilga.gov sends its certificate without the intermediate; the scraper fetches it
    from the certificate's CA Issuers address (real ilga.gov + Sectigo certificates)."""
    CERTS = Path(__file__).resolve().parent / "__snapshots__" / "certs"

    def test_ca_issuers_address(self):
        leaf = (self.CERTS / "ilga-gov-leaf.der").read_bytes()
        self.assertEqual(main.ca_issuers_url(leaf),
                         "http://crt.sectigo.com/SectigoPublicServerAuthenticationCAOVR40.crt")
        self.assertIsNone(main.ca_issuers_url(b"not a certificate"))

    def test_intermediate_is_never_a_root_of_trust(self):
        ctx = main.verified_context_with((self.CERTS / "ilga-gov-intermediate.der").read_bytes())
        self.assertEqual(ctx.verify_mode, main.ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)
        self.assertFalse(ctx.verify_flags & getattr(main.ssl, "VERIFY_X509_PARTIAL_CHAIN", 0))


if __name__ == "__main__":
    unittest.main(verbosity=2)
