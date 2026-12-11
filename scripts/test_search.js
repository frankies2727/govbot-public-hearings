// Offline tests for site/assets/search.js (the scorer, the query parser, the filters).
// Run: node scripts/test_search.js
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const S = require("../site/assets/search.js");

const NOW = new Date("2026-12-08T18:00:00Z");   // noon in Chicago, Tue Dec 8
const data = S.prepare({
  generated_at: "2026-12-08T00:00:00Z",
  places: {
    il: { n: "Illinois", k: "state", h: "illinois il", z: "America/Chicago" },
    or: { n: "Oregon", k: "state", h: "oregon or", z: "America/Los_Angeles" },
    usa: { n: "U.S. Congress", k: "congress", h: "us congress usa", z: "America/New_York" },
    us: { n: "USA (Federal)", k: "federal", h: "usa federal us" },
    chi: { n: "Chicago City Council", k: "local", h: "chicago city council chi", z: "America/Chicago" },
  },
  rows: [
    { p: "il", i: "il-1", d: "2026-12-09T10:00:00", w: "Wed Dec 9", c: "Housing", s: "Rent", l: "Room 114",
      b: [["HB 1234", "Tenant Protections"]], h: "housing hb 1234 hb1234", t: "rent room 114 tenant protections", o: 1 },
    { p: "il", i: "il-2", d: "2026-12-20T10:00:00", w: "Sun Dec 20", c: "Education", s: "", l: "",
      b: [], h: "education", t: "schools" },
    { p: "il", i: "il-old", d: "2026-12-01T10:00:00", w: "", c: "Housing", s: "", l: "", b: [], h: "housing", t: "" },
    { p: "or", i: "or-1", d: "2026-12-10T08:00:00", w: "", c: "Water", s: "Public hearing on drought", l: "",
      b: [], h: "water", t: "public hearing drought" },
    { p: "usa", i: "usa-1", d: "2026-12-09T09:00:00", w: "", c: "Senate Judiciary", s: "Business meeting", l: "",
      b: [], h: "senate judiciary", t: "business meeting" },
    { p: "us", i: "us-1", d: "2026-12-15", w: "", c: "EPA", s: "Clean water rule", l: "", b: [["2026-1", ""]],
      h: "epa 2026 1 20261", t: "clean water rule", o: 1 },
    { p: "us", i: "us-9", d: "2026-12-20", w: "", c: "DOL", s: "Agency Information Collection Activities: pension rule", l: "", b: [],
      h: "dol", t: "agency information collection activities pension rule", o: 1, u: "https://fr9", f: 1, n: 1 },
    { p: "chi", i: "chi-1", d: "2026-12-10", w: "", c: "Finance", s: "Café licensing", l: "", b: [], h: "finance",
      t: "cafe licensing", o: 1, k: "2026-12-08T09:00:00" },
    { p: "chi", i: "chi-2", d: "2026-12-11", w: "", c: "Zoning", s: "", l: "", b: [], h: "zoning", t: "", x: 1 },
  ],
});
const ids = (q, f) => S.search(data, q, f, NOW).groups.flatMap((g) => g.rows.map((x) => x.r.i));

test("fold matches the scraper's fold", () => {
  assert.equal(S.fold("U.S. Senate: Café—H.B. 1234"), "us senate cafe hb 1234");
});

test("bill numbers with or without spaces and dots", () => {
  for (const q of ["HB 1234", "hb1234", "H.B. 1234", "hb-1234", "1234"]) assert.deepEqual(ids(q), ["il-1"], q);
  assert.equal(S.parse("ward 5")[0].text, "ward5");            // merged, but its parts still match separately
  assert.deepEqual(S.parse("ward 5")[0].parts.map((p) => p.text), ["ward", "5"]);
});

test("any word order, prefixes, accents, place names and codes", () => {
  assert.deepEqual(ids("tenant illinois"), ["il-1"]);
  assert.deepEqual(ids("illinois tenant"), ["il-1"]);
  assert.deepEqual(ids("hous"), ["il-1"]);                    // a prefix; the past Dec 1 hearing is left out
  assert.deepEqual(ids("café"), ["chi-1"]);
  assert.deepEqual(ids("IL"), ["il-1", "il-2"]);
  assert.deepEqual(ids("or"), ["or-1"]);                      // a code alone isn't a stopword
  assert.deepEqual(ids("hearings in oregon"), ["or-1"]);      // "in" dropped, hearing ~ hearings
});

test("one typo in a word of 5+ letters, never in a short word or a number", () => {
  assert.deepEqual(ids("educaton"), ["il-2"]);
  assert.deepEqual(ids("eduaction"), ["il-2"]);               // two letters swapped
  assert.deepEqual(ids("finanse"), ["chi-1"]);
  assert.deepEqual(ids("hb 1235"), []);
  assert.deepEqual(ids("epz"), []);
});

test("synonyms: hearing/meeting, testimony/testify/comment", () => {
  assert.deepEqual(ids("meeting oregon"), ["or-1"]);
  assert.deepEqual(ids("hearing judiciary"), ["usa-1"]);
});

test("filters: open for comment, this week, kind", () => {
  assert.deepEqual(ids("", { open: true }), ["il-1", "us-1", "us-9"]);   // Chicago's comment deadline has passed
  assert.deepEqual(ids("", { week: true }).sort(), ["chi-1", "chi-2", "il-1", "or-1", "usa-1"]);   // the Dec 15 deadline is 7 days out
  assert.deepEqual(ids("water", { kinds: new Set(["federal"]) }), ["us-1"]);
  assert.deepEqual(ids("", { kinds: new Set(["local"]) }), ["chi-1", "chi-2"]);   // canceled last
});

test("a better match ranks its place first; rows soonest first", () => {
  const res = S.search(data, "water", null, NOW);
  assert.deepEqual(res.groups.map((g) => g.code), ["or", "us"]);   // committee "Water" beats a subject word
  assert.equal(res.total, 2);
  assert.equal(S.top(res, 1)[0].r.i, "or-1");
});

test("did you mean, and nothing for an empty query", () => {
  assert.equal(S.suggest(data, "drawght", null, NOW), "drought");
  assert.deepEqual(ids("drougth"), ["or-1"]);                 // one swap is just a typo: found directly
  assert.equal(S.suggest(data, "housing", null, NOW), null);
  assert.equal(S.search(data, "", null, NOW).total, 0);
  assert.equal(S.search(data, "zzzz qqqq", null, NOW).total, 0);
});

test("highlighting matcher", () => {
  const hit = S.matcher(S.parse("hb1234 tenant"));
  assert.ok(hit("HB 1234") && hit("Tenants") && !hit("Housing"));
});

test("dates", () => {
  assert.equal(S.prettyDue("2026-12-09T17:00:00"), "Wed Dec 9, 5:00 PM");
  assert.equal(S.addDays("2026-12-30", 6), "2027-01-05");
  assert.equal(S.nowIn("America/Chicago", NOW), "2026-12-08T12:00");
});

test("every open federal comment period: paperwork reviews rank last, off-page ones link out", () => {
  const res = S.search(data, "rule", null, NOW);
  const us = res.groups.find((g) => g.code === "us");
  assert.deepEqual(us.rows.map((x) => x.r.i).sort(), ["us-1", "us-9"]);
  assert.deepEqual(S.top(res, 6).map((x) => x.r.i).slice(-1), ["us-9"]);   // the rule outranks the paperwork notice
  assert.equal(S.hearingHref("./", { p: "us", i: "us-9", u: "https://fr9", f: 1 }), "https://fr9");
  assert.equal(S.hearingHref("./", { p: "us", i: "us-1" }), "./#hg-us/us-1");
});
