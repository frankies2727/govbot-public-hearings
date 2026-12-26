# Working in this repo

The Govbot Public Hearings site: a static page (`site/index.html`) plus a stdlib-only
Python scraper (`scraper/main.py`) that a GitHub Action runs every 12 hours. Vercel serves
`site/` with no build step. See README.md for the layout.

## Before calling any change done

Run every change — feature, fix or redesign — through these five questions, and say what
you found when you report back:

1. **Is it built in the most secure way?** No secrets in the repo or the browser; outside
   text (hearing titles, committee names, feed text) escaped before it hits the page
   (`textContent`, never raw `innerHTML` with outside data); external links
   `rel="noopener"`; only documented public APIs, never scraped search pages.
2. **Is it built in the most efficient way?** The page downloads only what it shows;
   animations stop when unseen and animate only `transform`/`opacity`; no live SVG filters.
3. **What regressions could it introduce?** Check both themes, phone + desktop, reduced
   motion, the RSS popover, `#hg-<code>` links, search, and the feeds, and accessibility: keyboard
   alone, names a screen reader can read, 4.5:1 text contrast (ACCESSIBILITY.md). Prove it: run
   `python3 scraper/test_scrape_hearings.py` and `node scripts/test_search.js`, and click through with
   `python3 -m http.server -d site`.
4. **Is there dead code, duplicate logic or an unused component?** Delete leftovers.
5. **Is anything more complicated than it needs to be?**

## Rules

- **Scraping:** follow `.claude/skills/web-scraping/SKILL.md` for all scraping work (CLAUDE.md's rules win where they differ).
- **Don't run "Refresh hearings" by hand after a change (per request).** The 12-hour schedule picks it up.
- **Scraper:** Python standard library only. Pure `parse_*` functions are tested offline
  against `scraper/__snapshots__/raw/`; only `fetch_*` touches the network. Fail-soft: a
  source outage gives zero hearings for that source, never a crash. After an intended
  output change run `bash scraper/render-snapshots.sh` and review the diff.
- **Never invent data.** A hearing, bill or comment link comes from its official source.
- **The header, drawer and footer belong to Govbot.** Don't edit them here; they're copied
  from `chihacknight/govbot` `docs/theme/header.html` + `footer.html` by
  `scripts/sync_shell.py`. `govbot.css`, `govbot-shell.js`, `govbot-utils.js` and the
  flags load from Govbot's site by full address.
- **Feed addresses are public promises.** `site/hearings.xml` and `site/hearings/<name>.xml`
  are followed in people's readers; keep their names (`hearing_feed_name`,
  `bill_feed_name` in `scraper/main.py`). Govbot republishes copies of these files at
  `getgovbot.org/dashboard/hearings.xml` and `.../hearings/`, and its
  homepage, search and elections pages read `hearings.json` the same way, so keep the
  JSON shape (`schemas/govbot.hearings.schema.json`) backward compatible.
- `SITE_URL` in `scraper/main.py` is this site's address; feeds' links point there.
- **No one else's API to lean on (per request, Nov 2026).** New places come from code we run
  against the government's own site, never a third-party service that can shut off. Open
  States' meeting scrapers run in their own workflow step (Docker), so `scraper/main.py`
  itself stays standard-library only and just reads their JSON files.
- **Every hearing link is that hearing's own (per request, Nov 2026).** Its official page, else its own agenda or
  notice, else its video/audio page — never a calendar, schedule, meeting list, search page or committee profile.
  With nothing specific, the row links the official calendar it was listed on, labelled as its source ("Source:
  <place>'s meeting calendar ↗", `calendar_url`, set only then; Senate: its schedule page) — per request, as a fallback.
  `specific_link` (`_GENERIC_LINK` minus URLs with a meeting id, `_MEETING_ID`) + "shared by two meetings of the
  same place = a list page" (`load_os_events`) + a shared file named with the meeting's date still counts
  (`_date_tokens`, Kentucky's "12-1-26 Agenda.pdf"). Senate rows link their senate.gov video page or nothing.
  The page labels the link by what it opens (`linkLabel`: "Hearing details / Hearing agenda / Watch the hearing ↗").
  "See all N ↗" lists are the only links to a list. Tests: `HearingLinks`.
- **Own links found where the meeting scrapers drop them (Dec 2026, per request).** `add_own_links` (each refresh, after
  enrichment) reads a place's own data and matches each calendar-only meeting by local start time + name (`match_own_links`,
  never on time alone): Alabama's meeting list (`parse_al_meetings`, the GraphQL its schedule page loads → `/schedule/<id>`),
  South Dakota's `Documents/Schedule` (`parse_sd_schedule` → the agenda page, only once it's published: a 404 until then) and
  Guam's public Google Calendar (`parse_gu_calendar` → the event's attached agenda PDF, else its own event page). Link rules:
  a meeting's own path counts (`_MEETING_ID`: Virginia's Commonwealth Calendar `/Event/Details/<id>`, Alabama's
  `/schedule/<id>`); a BoardDocs front page and South Dakota's committee profiles (`/Committee/<id>/Detail`) don't.
  `drop_empty_and_repeats` (every run) leaves out a meeting listed twice (same place, name and start, with links and subjects
  that don't disagree; the one with its own link stays: Iowa's joint meeting on both chambers' pages; two meetings at one
  time with their own pages, like Chicago's public hearing and committee meeting, both stay) and an entry that's only a chamber's
  name with no subject and no link (Minnesota's "Senate" on days the offices are closed; South Carolina's bare floor days). **Arizona's Capitol events are left out** (per request, Dec 2026): advocacy days, receptions and races have no page of their own and aren't hearings; Arizona's committee meetings always come with their agenda, so an Arizona entry with no link of its own is a Capitol event.
  Checked Dec 26, 2026: still no per-meeting page anywhere for Mississippi's hearings (Arizona's Capitol events have none either, so
  they're left out); Tennessee, West Virginia, Connecticut, Iowa and the CTA post each
  meeting's agenda only days ahead, and the existing readers pick it up then. Tests `MorePlaces.test_each_meeting_gets_its_own_link`,
  `test_repeats_and_empty_entries_left_out`; fixtures `raw/al_meetings.json`, `sd_schedule.json`, `gu_calendar.ics`.
- **No dead links (per request, Nov 2026).** Each refresh asks every upcoming meeting's own link whether it's still
  there (`drop_dead_links` / `link_gone`: HEAD then GET, only a 404/410 counts; timeouts and blocks never do). A gone
  link (Kentucky renamed an agenda after moving a meeting) is replaced by the place's official calendar as
  `calendar_url` ("Source: …"), from its other records or `PLACE_CALENDARS`. Checked Nov 29, 2026 across all 894
  links: Kentucky's agenda and Idaho's moved testimony page (now `/resources/leg-accessibility-pub-testimony/`) were
  the only dead ones; Chicago's notices only downloaded (fixed); congress.gov, the NY Senate and legvi.org show a
  bot check to automated browsers but open for people. Test `MorePlaces.test_dead_link_falls_back_to_the_calendar`.
  A data-download page is never shown as a "calendar" (`_NOT_CALENDAR`, `calendar_for`): New Jersey's Open States source
  was `downloads.asp` (an old address that times out), now its `/legislative-calendar`. Illinois, Connecticut, the Ohio
  Legislature and Pennsylvania only look broken to curl (incomplete certificate chains / bot pages); they open for people.
  New Jersey also has a `/public-hearings` list, a candidate for its own reader.
- **Never link a data feed (per request, Nov 2026).** `is_feed` (`_FEED_LINK`: /api/, commevents.php, calendar-events,
  .json, odataservice, $format=) — unless it's a document (`_DOCUMENT`: .pdf/.doc/.htm or /document/, e.g. Georgia's
  agenda PDFs under /api/document/). Feeds are screened out of link candidates, `_set_os_link`, `has_official_link`
  and saved copies on restore. Connecticut's Open States scraper kept only its JSON feed as a source, so Connecticut now has its own
  reader (below); tests `HearingLinks`.
- **A blocked site gets one polite try with a real browser (per request, Nov 2026; loosened
  from "never get around a block").** When a public government page answers 403 or shows a
  bot check to simple requests (hi, mi, oh, mp, the NY Senate), it may be read with a real
  browser (Playwright, normal headers, realistic timing, a few requests per run) in its own
  workflow step. Still never: CAPTCHA solving, fingerprint spoofing, proxy rotation, logins,
  paywalls, or a browser running on through repeated blocks. If the browser is blocked too, the
  place stays out and the README says which protection stopped it.

## Page and scraper notes (carried over from Govbot's CLAUDE.md, Nov 2026)

`site/index.html` is participation-first and wears its own **"hand-drawn civic zine"** look (Nov 2026,
from the Govbot presentation deck; the shared header, drawer and footer are untouched): warm paper
`#FBFAF5` and near-black ink `#1B1A17` (dark theme = "night paper", the same marks inverted; `--z-*`
tokens in the page's `<style>`), **Roboto** only (Google Fonts, scoped to `.wrap` + the RSS popover;
hierarchy from size), 2px ink outlines on rounded shapes, hard 4px offset ink shadows (no blur) on the
buttons that take you somewhere, **pencil-sketch double lines** behind each card (`.z-card` /
`.hg-frame` `::before/::after`, z-index −1 inside the isolated `.wrap` / `.participation-grid`; the
hearings cards get theirs from a `.hg-frame` wrapper because the federal card scrolls and would clip
them), and a thin, slightly tilted **paper frame** around the content (`.wrap::before`, doubled by `.wrap::after`).
A **"Pencil layer"** at the end of the page's styles pushes it to a heavy graphite sketch: SVG-noise
paper grain + faint smudges on the body; the doubled sketch outlines get uneven hand-drawn corners
(irregular `border-radius`, one partly dashed) — **no live SVG filters**: turbulence filters on the outlines
(Nov 2026) made the page ~3× slower to load and scroll on a phone-speed CPU, so they were removed;
coloured-pencil hatching on the coloured pills kept to their padding — the text sits on a solid patch of the
same colour (content box, `--pf`), since hatching behind small type was unreadable (Nov 2026) and faint hatching inside cards; scribbled underlines under section titles, a scribbled circle round
"say." (`.hh-circle`); pencil rules instead of dashed lines; and margin doodles by the section titles (a desk microphone by "Pick a place" (`assets/sketch-mic.svg`, hand-written SVG: grille head, gooseneck, weighted base, nameplate), a question bubble by "FAQs", a pencil by "Witness slips"; `--doodle` masks). All static masks/gradients, nothing animated. Colour only
marks where you are: the deck's four section colours `--z-c1..c4` (#8EC5F0 blue, #8FD9A0 green,
#FFD166 yellow, #F4A3C0 pink; text on them is always dark ink). Top to bottom: a hero card (caps eyebrow
"Hearings & public comment", "Have your say.", the tagline, a green pencil-shaded **"See our data on GitHub ↗"** pill (`.hh-gh`, the octocat inline, → this repo),
the search box, and the **hearing-room drawing with coloured-pencil fireworks over it** (Dec 2026, per request: the
"250th" lettering and its marker swipe, and the two big number cards "N upcoming hearings…" / "N jurisdictions", were
removed as too much going on) — `drawFireworks()` builds five bursts in `#hh-fw` (`.fw-stage`, absolutely over the
drawing, in its upper part: ceiling, banner, flags, never the people), each ray doubled by a lighter sketch line with
fixed seeded jitter, on short dotted trails, in fixed colours (`--fc`, the six of the "say." circle: the drawing is light
paper in both themes); **every moving piece is its own small HTML box holding a still SVG**, and only the box moves
(transform/opacity, so the compositor animates it with zero repaint). They wait until the room's colour has filled in
(`.hr-anim:not(.is-done)` hides them; `is-done` on the colour layer's `animationend`), pause off screen
(IntersectionObserver), are left out under reduced motion (all five at once would cover the drawing), and a **"Pause animation" / "Play animation" button**
under the drawing (`#fw-pause`, hidden under reduced motion; `.hh-art.is-paused` pauses the fireworks and the drawing;
remembered in `localStorage` `ph-motion-paused`, and a visit that starts paused shows the finished drawing, WCAG 2.2.2);
then **01 Pick a place**, the map (see "Map-first layout" below). The federal kinds' sections take the colours in turn too (`fedN`). Status chips are small
all-caps ink-outlined pills; colour only where it means something: "Comment due" yellow, "Public
comment open" / "Live hearings" green, "Canceled" pink. The White House hero art and the old colour
fireworks canvas were retired with this redesign (`whitehouse-hero.png` deleted). **Following by RSS** (`#rss-pop`, one popover for the "Follow all", per-state, per-bill and per-hearing
buttons): the feed address with Copy, one-tap "Add to Feedly / Inoreader / NewsBlur" links, "Preview the feed"
(the `feed.xsl` page) and **"Copy a link to share"** (the page's `#hg-<code>` section, which previews as a page
with the `og:` tags in `site/index.html`'s head + `site/assets/og-hearings.png` — "Govbot · Public participation / Your voice belongs in
the room. / Find a hearing. Weigh in.", the White House line art kept on the right), plus a line saying a feed address is for
a reader app, not a post. Feed items (`_add_item` in `scraper/main.py`) lead with the subject
(or committee) and the date, and carry a labelled HTML description (Committee / Where / When / Place / Bills with
titles and links / Take part / Details) that readers and `feed.xsl` (`disable-output-escaping`) render. The pill
next to each jurisdiction's name, and each row's action pill, read **"Official: file a witness slip / sign in to
testify / submit testimony / comment portal ↗"** (`PARTICIPATION`). **One link and one follow button per hearing** (per request, Oct 2026): the filled pill opens the
hearing itself — **"Hearing details ↗"** to its `details_url`, **"Open this rule ↗"** for federal — falling
back to `witness_slip_url` only when a hearing has no page of its own; the place to take part is the
"Official: …" pill by the jurisdiction's name (the `witness_slip_url` table is in
`scraper/README.md`). The bill chips no longer carry their own RSS trigger (the per-bill
feeds are still built; nothing on the page links them), so each row has just "Follow (RSS)". Counts in
the map labels and chips, "x of y showing" and "See all N" carry thousands separators (`fmt`). Feed titles say it all
on one line for widgets that show only titles: "Illinois · Housing Committee — Sep 9, 2026, 2:00 PM ·
HB25, SB1486"; federal "USA (Federal) · <rule> (<agency>) — Comments due Oct 16, 2026". The `<title>` was also corrected (it had been a stray "Legislation Dashboard").
The hearing/participation render engine is otherwise unchanged.


The scraper `scraper/` taps ilga.gov, leg.wa.gov,
malegislature.gov, and akleg.gov directly (not OpenStates), plus **USA (Federal)**: every proposed rule /
rule whose public comment period is open, from the keyless **Federal Register API** (`parse_fr_documents`,
one request, ~200 rules, each linked to its own Regulations.gov comment form; **only the 7 closing
soonest** (`SHOW_MAX`, applied in `assemble` via `federal_preview`) ship in `hearings.json`, and the rules
section ends with a **"See all N ↗"** button (`.hgroup-more`) to the
Federal Register's own search for the same set (`open_total` / `full_list_url` on the `us` jurisdiction
entry). The ~800 open **notices** (announcements that ask for comments without being a rule) are fetched too
(a second query, `fetch_fr` follows the API's 1,000-per-page `next_page_url`), sorted into plain kinds by
title (`fr_notice_category` / `NOTICE_CATEGORIES`: Requests for ideas & information, Environment & wildlife
reviews, Permits/licenses/approvals, Meetings, Privacy & government records, Forms & paperwork reviews
(~70%), Other — paperwork is matched first), and only the **2 closing soonest per kind** (`NOTICE_SHOW`)
ship, each record carrying its `category`; the `us` entry adds `notice_total`, `notice_categories`
(key/label/full count) and `notice_list_url` (the Federal Register's search for every open notice — it
has no list of Govbot's kinds). The page draws the federal group with `federalSections`. **The whole
federal card is one shorter scroll box** (`.hgroup--fed`, 640px; 540px on phones, an ink scrollbar): its header ("USA (Federal) · x of y showing · Follow this state (RSS)") is **sticky**
at the top, and each kind's title (`.fsec-h`) sticks just under it (`--fed-head-h`, the header's height
measured by a ResizeObserver, since it wraps on phones). The rules sit in their own colour-bordered box
(`.fsec-rows`, its kind's colour on a dot before the title, no inner scroll) reading "7 of N showing" with **"See all N ↗"** (the
Federal Register's list), then **"Other federal notices open for comment"**: one short block per kind,
each clearly labelled with its kind and "2 of N showing" (`fedSection`; `noticePreview` keeps 2 per kind
even from an older file), and **one** button at the bottom — **"See all Y ↗"**
→ `notice_list_url`. (The per-kind "See all" buttons, the `notices-<kind>.json` lists and the scraper's
`--notices-dir`/`notice_lists` were removed with this.) **Every state list shows at most 7**
(`SHOW_MAX`), reads **"x of y showing"** (`showing()`; the federal header totals rules + notices), and a
longer list ends with just a **"See all N on <site> ↗"** button to its `portal_url` (`seeAllRow` / `seeAllLabel`: the
link's host minus "www.", e.g. "on azleg.gov", per request, so it's clear it leaves; no line of text before it) — search's `#hg-<code>` links land on the state's section, which may
not show a hearing past the 7th (the states' `.hgroup-rows` scrollbars are ink);
the old Regulations.gov `DEMO_KEY` path was rate-limited and its placeholder seed had expired, so both
were removed) — federal leads the list, above the states. It writes `site/hearings.json` + a whole-calendar
RSS `hearings.xml` + granular RSS feeds under `site/hearings/` — per bill
(`<jurisdiction>-<NORMALIZED_ID>.xml`), per jurisdiction (`<code>.xml`), and per hearing
(`hearing-<id>.xml`) — so a reader can follow one bill, a whole state, or a single hearing
(schema `schemas/govbot.hearings.schema.json`), plus a static 56-jurisdiction participation
directory `site/participation.json` (schema
`schemas/govbot.participation.schema.json`). Passing `--participation <file>` also emits an
empty placeholder `<code>.xml` for every participation state with no live hearings yet, so
each place's panel carries a "Follow this state (RSS)" link that starts empty
and fills when that state opens (its filter box has a colored border + search icon). `.github/workflows/refresh.yml` rebuilds the feed every 12 hours. Hearings parsers are
offline-snapshot-tested: `python3 scraper/test_scrape_hearings.py`.

**Sketchbook layer (Nov 2026, per request: "too polished, more pencil sketch").** The last block of the page's
styles turns the ink drawing into a graphite wireframe: lines are pencil grey (`--z-graphite` / `--z-graphite-2`,
`--z-line` 1.5px), boxes squarer (`--z-radius` 5–8px, pills stay round), each card's two extra outlines are now
straight pencil passes whose top/bottom and side lines **run past the corners** (`.z-card` / `.hg-frame`
`::before/::after`), cards are the paper itself (light `--z-card` #FDFCF8), buttons, chips and letters are **shaded
in pencil** (`--z-pencil`, two crossed hatch gradients) with smudged graphite shadows (`--z-press`) instead of hard
ink ones. All text stays in **Roboto** (a hand-lettered heading font was tried and dropped, per request). A still **pencil** doodle (`assets/sketch-pencil.svg`, a
graphite-filled CSS mask) sits by 02 Witness slips; by 01 stands the **hearing room drawn while you watch** (below).
Both come from `scripts/sketch_doodles.py` (re-run it after changing a shape or the drawing; needs Pillow + numpy). The sketch layer itself is static (no filters, nothing animated; only the
hearing-room drawing and the hero fireworks move); text keeps the full-contrast ink. The circle round "say." (`.hh-circle::after`) is a heavy loop plus a lighter second pass
with room around the word, so it reads as a circle in both themes rather than strokes through the letters.

**Map-first layout (Nov 2026, per request: "more of a map, users simply click the state/locality, less scrolling").**
The stacked per-state hearing lists, the 56-card "Weigh in — by state" grid, its A–Z letters and the "Jump to" pills were
replaced by **01 Pick a place** (`#places`): a **pencil map** of the states (`buildMap`, `assets/us-states.json`, a
copy of Govbot's legislation-map outlines rounded to one decimal, ~36 KB gzipped), **outlines only, no fills** (Dec 2026,
per request): **every state a green outline whatever its hearings** (`--mp-line`, #8FD9A0 dark / #1E7B3C light), traced
again by a lighter, shifted pass (`.mp-pass`); places with hearings carry "WA · 41" labels; the picked one a thicker green
line drawn in the non-interactive `.mp-lines` layer above the shapes (`drawLines`, so no neighbour's line covers it and the
shapes keep their keyboard order); labels are just the state's letters and the chips under the map just names (no counts,
per request), under a "More public hearings:" label; `paintMap` writes counts,
names and outlines and runs again when the topics change. The chips under the map all get green borders, whatever their hearings, not fills. In the "How to take part" list each link is only as wide as its words (`display: table`), and the federal places' example lines sit outside their links (`.faq-place`). A click on one of those links, or on a panel's "Step-by-step guide for … →", opens the place's **whole guide in a pop-up**
over the dimmed page (`openGuide` / `guidePopup`, a `<dialog>` `#guide-dlg`; Esc, ✕ or the backdrop close it; any
`a[data-guide]`): flag, name, pills, the answer sentence, how-to, its participation button (`partLink`, shared with the
panel), "See its N upcoming hearings" (closes and picks the place), then the guide page's Steps, Tips and FAQs
(`guideSections`: `places/<slug>.html` fetched once, read with `DOMParser` as text only, no markup inserted; its hearing
list stays on the page). No separate page is opened; the links stay real links (`data-guide` from `sync_seo.py`) for new
tabs, crawlers and no-JS. **Every place we read is in the index** (`place_data` adds each `JURISDICTIONS` entry with no
hearings), so the map's "More public hearings:" chips match the guide list (Cleveland, the Park District, Congress and new
cities used to vanish while they had none). Chip names have no acronyms (Chicago Board of Education, Chicago Transit Board,
United States Virgin Islands). **Cities are dots where they are** (Dec 2026, per request): `CITY_PTS` holds each city's point in the map's own
coordinates (Albers USA of its longitude/latitude, as us-states.json was drawn, fitted to the map's box with d3-geo once;
within a few pixels), drawn for every city we read (`.mp-city`, focusable buttons, a pulsing ring when a topic matches);
`CITY_LBL` moves a name that would hit a neighbour or the edge. **State letters sit at each state's visual middle**:
`l` in us-states.json, the point deepest inside its largest piece (computed once in Python), and step aside when a city
dot is right there (Denver, Austin). USA (Federal), Chicago, DC and the territories are chips under the map (`OFF_MAP`), and
each state shape is a focusable `role=button` (the "All upcoming hearings" pill and the "pick from the list" `<select>` were
removed Dec 2026, per request, since they didn't follow the topic filter; "All upcoming" stays reachable from the intro
panel and `#hg-all`). Picking (`pick`) fills **one panel** (`#mp-panel`, sticky beside
the map on wide screens, under it on phones, scrolled into view): flag, name, "N upcoming" and how-to-take-part pills,
the place's how-to text and tips **folded in a "How to take part" `<details>`, closed by default** (`.mp-how`, per request; a "Show ▾" / "Hide ▴" pill right after its heading, `.mp-how-toggle`; the step-by-step guide link inside it), its "Official: …" portal button and "Follow this state (RSS)", then its hearings card (built
once per place by `renderHearings` into `groups[code]`; federal keeps its scrolling kinds). Before a pick the panel lists
the places with hearings as quick buttons (`showIntro`). Places merge the participation directory with the feed's
jurisdictions (`buildPlaces`, so Chicago has one). `#hg-<code>` links (search, shared feeds, Govbot's old addresses)
open that place (`openFromHash`, also on `hashchange`), and picking writes `#hg-<code>` to the address bar.
hearings.json, participation.json and the map load together (`start`, `Promise.allSettled`): any one can fail alone.
**"All upcoming hearings"** (offered in the intro panel; `#hg-all`): every place's
hearings and comment deadlines (`allUpcoming`, not canceled), **grouped by place** (USA (Federal) first, then A–Z; soonest
first within each; `pickAll`), under **sticky "Jump to" pills**, one per place in its colour with its count (`.mp-jump`;
one swipeable row on phones). A pill lands its group's heading just under the pills (measured, done twice because the
first move can pin them), inside the panel on wide screens or the page on phones; each group heading has "How to take
part →" to that place's panel. On phones the swipeable pill row shows a **swipe cue** (`.mp-jumpwrap`: the row fades at
an edge with pills past it, a "›" arrow on the right that nudges three times, `has-more` / `has-back` set on scroll).
Each place's group wears a **four-sided coloured-pencil border** in its pill's colour (`--gc`, traced again by a
lighter offset pass; deepened on light paper), and each pill takes its group's colour (`.mp-jumpchip`). **The pill follows you:** as you scroll the list, the pill of the place being read
fills in its colour, lifts and casts a pencil shadow (`aria-current`), and on phones the row slides to centre it
(`spy`, read once per frame from a passive scroll listener on the panel and the page; it unhooks itself once the
list is replaced; instant under reduced motion). The panel's pencil outlines and the page's paper frame are straight (no tilt), since over
a page this tall a fraction of a degree drifts into the text. **No map legend** (removed Dec 2026, per request: every place will soon have data). **FAQ boxes** are drawn by hand: wobbly corners, a slight tilt each way and two loose pencil passes (`.faq-item.z-card`). **No section numbers** (the giant "01"/"02" were removed,
per request); the headings are "Pick a place" and "Witness slips, Illinois".

**The hearing room, sketched while you watch (Nov 2026, per request), in the hero beside the fireworks.** `#hr-art`
in `.hh-art` (drawing + fireworks side by side; stacked under the heading below 1000px, the fireworks capped at 220px on
phones): a coloured-pencil drawing of people at a hearing ("Open government: in the room, for the people"),
`assets/hearing-room.webp` (600×400, ~60 KB, `fetchpriority=low`). A **coloured pencil** (`assets/pencil-color.svg`:
graphite point, wood cone, yellow body, ferrule, pink eraser), held at an angle, sketches its pencil lines
(`assets/hearing-room-lines.webp`, ~60 KB, from `sketch_doodles.py`'s `pencil_lines`) in **8 back-and-forth strokes**,
scribbling up and down as it goes (`.hr-pencil i`, `hr-scribble`), then the colour fills in: about 8 s, transform and
opacity only, once, when on screen. `drawHearingRoom` adds `.hr-anim` at once (blank paper), and only when the figure
is on screen loads the lines picture and builds the 8 `.hr-band` strips and the pencil, then `.is-on`. So without JS,
without IntersectionObserver or under reduced motion the page loads just the finished colour drawing.

**The circle round "say."** is six coloured-pencil loops (`.hh-circle::after`, an SVG background): #5EBD3E, #FFB900,
#F78200, #E23838, #973999, #009CDF, each a little off the last with a grainy broken line beside it; fixed colours, so
it reads the same in both themes; it sits behind the word (`z-index: -1` inside the isolated `.hh-circle`) with room
around it, so the letters are never covered. **Topics and More locations** (`.rb-box` around `#tp-row` and the chips under the map) wear Govbot's moving six-colour
border as a squared outline (Dec 2026, per request): a conic gradient spinning behind a paper-coloured inner box
(`.rb-in`, `--rb-fill`), transform only, paused off screen (`watchRainbows`), still under reduced motion. The spinning square is as wide as the box's diagonal (`--rb-d`, a ResizeObserver), so a tall box on a phone has its border all the way round.

**02 Witness slips, Illinois (Nov 2026).** A section (`#witness-slips`, yellow `--z-c3`) under the map, shown only while
Illinois is picked (`#witness-slips` links open Illinois at it; the Illinois panel links down to it):
a numbered **how-to** (pick a bill while it's posted, open its slip form from the bill's ilga.gov page, "Self" / "N/A"
for filing as yourself, Proponent / Opponent / No position, "Record of appearance only", a free my.ilga.gov account)
with a note that **slips are public**, beside a **tracker** (`renderSlips`): every bill on an upcoming, not-canceled
Illinois hearing, once (its soonest hearing), closing soonest first, each with a "Closes today / tomorrow / in N days"
chip (slips close when the hearing starts; `wsCloses`), its Govbot title and topics, committee + time + room, the
slip counts when the opt-in `--slips` step filled them, "File a slip ↗" (the bill's ilga.gov status page, which
carries the working Witness Slips button), "The hearing ↗", and **☆ Save** (bill ids in `localStorage`
`ph-saved-slips`, this device only, try/catch'd). Search, a topic filter built from the bills' own Govbot topics, and
a "★ Saved" toggle. No positions are taken. With no bills posted (between sessions) it says so and offers the
Illinois RSS feed. Inspired by Strong Towns Chicago's witness-slip page and tracker; the words and design are our own.

**Chicago City Council (Nov 2026), the first city.** Code `chi` (three letters so it never clashes with a
state; the schema's code pattern is `^[a-z]{2,3}$`). `parse_chi_meetings` reads the City Clerk's keyless eLMS API
(`api.chicityclerkelms.chicago.gov/meeting-agenda`, one request, fixture `raw/chi_meetings.json`): every council and
committee meeting, its time converted from UTC to Chicago wall-clock, `details_url` = the Clerk's meeting page,
`witness_slip_url` = the meeting's Notice PDF (it names where written comments go; the page doesn't link it — the
Clerk's storage sends it as `application/octet-stream`, so it only downloads, which on a phone looked like nothing; the
row's one link reads "Hearing details & notice ↗" to the Clerk's meeting page, which previews the notice). `chi_comment_deadline` pulls
"Written Public Comment Deadline: …" out of the published comment into `comment_deadline`; the rest is `title` (the
subject). The page shows Chicago's subject line and a "Comments due …" chip only while that deadline is ahead, never
"Public comment open" without one; "See all" goes to the Clerk's meeting list (`full_list_url`), and the RSS button
reads "Follow this city". **Agenda items (Nov 2026):** each committee meeting's posted Agenda PDF (`chi_agenda_pdfs`; the API's
own agenda list is empty for almost every committee meeting) is read with `pdftotext` (`pdf_text`, a system tool
the refresh workflow installs; fail-soft) and every Clerk record number in it becomes a bill, in agenda order, at most
`CHI_AGENDA_MAX` (40) per meeting (`parse_chi_agenda_text`; layouts differ by committee, so no title is parsed). City
Council agendas (~650 items) are skipped. The refresh downloads Govbot's `bills/chi.json` and `chi_aux.json`, so
`enrich_from_govbot` adds each item's title and topics (~95% matched). Agendas post a few days before a meeting, so
items appear on a later refresh. (The "via govbot ↗" links were removed, per request.)

**A comment deadline comes first (Dec 2026, per request).** A meeting with its own written-comment deadline
(`comment_deadline`, Chicago's today) shows that deadline first in its row, "Comment due" while it's ahead and
"Comments closed" (pink) once it has passed, then "Hearing" and the meeting time, so a row never reads as if
comment were still open; lists sort by `actBy` (the deadline while open, else the meeting), and the feed item says
"Comments due …; hearing …" (`_add_item`; test `MorePlaces.test_comment_deadline_comes_first_in_the_feed`).

**Past meetings drop off between refreshes (Nov 2026).** The data is rebuilt twice a day, so the page leaves out any
hearing whose day has passed in its own place's time zone (`notPast`, and the index counts by each place's `tz`; a
federal comment period once its deadline has). (Prompted by a Chicago Finance meeting on Nov 30 that looked past; the
Clerk's final agenda confirmed the date: SO2026-0027231 is item 8, substituted earlier on Nov 16.)

**The page's data, split by place (Nov 2026, ahead of the January sessions).** The page no longer downloads
`hearings.json` (517 KB for 568 hearings; ~5 MB expected in session). `write_place_data` / `place_data`
(`--place-data-dir`, the refresh writes `site/hearings-data/`) splits it into `index.json` (the jurisdictions entries +
`summary`: each place's `tz` and its hearings as `[date, flags]`, flags 1 canceled / 2 open for comment / 4 federal
notice; 17 KB, 2.6 KB gzipped) and `<code>.json` (that place's hearings). The page loads the index first (preloaded) for
the map, counts, stats and picker (`renderHearings` → `counts`, `upcomingN`, `totalUpcoming`, `gis`), fetches a place's
file the first time it's opened (`loadPlace`, cached; a failed fetch is retried on the next pick; `pickToken` ignores a
slower load for an older pick), and "All upcoming" fetches every place with something ahead (`pickAll` → `drawAll`).
Illinois's file also feeds the witness-slip tracker (`renderSlips` runs when it loads). Past-day rows are left out in
both the counts (`summary` dates vs the place's `tz`) and the loaded rows (`notPast`). `hearings.json` is still written in
full and unchanged: Govbot's homepage, search and elections pages, and anyone reusing the data, read it. Test
`MorePlaces.test_page_data_split_by_place`.

**Speed (Nov 2026).** The `<head>` preconnects to Govbot's site and Google Fonts first, preloads `hearings-data/index.json`,
and fetches all three font families in one stylesheet, loaded without blocking the first paint (`media="print"` swapped
to `all` on load, with a `<noscript>` copy). Each place's hearings card is built the first time it's picked
(`groupFor`, from `pending`), not all at load; the map is its own layer with `contain: layout paint`, and hover and the
pick are outline changes; `us-states.json` holds whole-pixel
absolute points (~28 KB gzipped). Measured on a 4×-slower CPU: main thread blocked during load 162 ms → 59 ms, page
nodes ~3,950 → ~2,090, first paint 804 → 676 ms. `govbot-utils.js` is `defer`red in the head (a synchronous
cross-site script mid-page used to stop the page from being read until it arrived), so the page starts its data
work on `DOMContentLoaded`, which runs after deferred scripts. The jump pills animate only `transform` (their
"you are here" background and shadow used to animate on every scroll), and the inner scroll boxes (`.hgroup-rows`,
`.hgroup--fed`) carry `contain: paint`. Measured on slow 4G with a 4x-slower CPU: hearings on screen 3.2 s → 2.3 s.


**Every other state: Open States' meeting scrapers + a `data/` archive (Nov 2026).** The refresh workflow's
"Scrape state meeting calendars" step runs `openstates/scrapers` (Docker, `<code> events --scrape`, 8 at a time,
15 min cap each) for every place in `OS_STATES`: each reads its legislature's own website (the same open-source
project Govbot's bills come from). Each place's `event_*.json` land in `$RUNNER_TEMP/os/<code>/` with an `_ok` file
when the scraper finished ("no objects returned" = none posted, still ok). Left out: il wa ma ak (our own scrapers
win), ca (database dump), ny dc in usa (need an API key; add a repo secret + env to enable), oh mp (`cloudscraper`),
mi (403). `load_os_events` / `parse_os_event` turn them into hearing records: UTC → local time by `STATE_TZ`; local
midnight = "time not posted" (NJ); id `<code>-os-<sha1 of upstream id | page+name+start>` (Open States' `_id` changes
every run); chamber from the committee name (`_os_chamber`); agenda bills (`_os_bill_id`, url null → the row links
the meeting page); `_plain` strips HTML/entities and link-label lines ("(Agenda)", VA); a title that only repeats the
committee or the location is dropped; rows named after a time of day (`_os_junk_name`, MS's misread PDF) are
dropped. Jurisdiction entries for these places come from `site/participation.json` (`participation_jurisdictions`;
the schema's `participation` enum now has its eight kinds). **`data/<code>/<id>.json`** (`archive_hearings`) keeps
every meeting forever (minus Govbot's `govbot_*` enrichment, plus `first_seen`); a run rewrites a file only when
it changed; an upcoming meeting is deleted only after a *finished* scrape of that place stops listing it. A place
whose scraper broke shows its stored upcoming meetings (`restore_from_archive`); `data/_status.json`
(`update_status`) counts failed runs and the run prints a `::warning::` at 3. Federal isn't archived.
**Downloads** (`write_downloads`, `site/downloads/`, rebuilt every run): `hearings-<code>.csv` (all meetings on
file) + `hearings-all.csv` (UTF-8 BOM, CRLF, formula guard), `<code>.ics` (upcoming; UTC times, no invented end
time, DTSTAMP = `first_seen` so files don't churn), `manifest.json`. The place panel links "Add to my calendar (.ics)
· Spreadsheet (CSV)" for every place with hearings but federal. `data/README.md` documents it (CC BY 4.0). Tests:
`OpenStatesMeetings` / `ArchiveAndDownloads` against real files in `__snapshots__/raw/os_events/`. On Nov 28, 2026
(most legislatures out of session) the run found 351 upcoming hearings in 27 places; expect several thousand in
session, so `hearings.json` (258 KB, 25 KB gzipped then) may need splitting per place.

**Answer engines (AEO / GEO, Nov 2026, per request).** The map is JavaScript, which most search and AI crawlers
don't run, so the answers also exist as plain HTML: (1) **`site/places/<slug>.html`**, one short page per place (57:
participation.json + Chicago; slug = lowercase name, `us` → `federal`, `chi` → `chicago`; `place_slug` in Python,
`placeSlug` in the page), rebuilt every refresh by `write_place_pages` (`--places-dir`, with `site/sitemap.xml`): the
answer in the first sentence ("To weigh in at a Virginia legislative hearing, …", `ACTION` per participation kind),
the place's how-to, numbered steps (`STEP`), up to 40 upcoming hearings, FAQs, and JSON-LD (FAQPage, HowTo,
BreadcrumbList, an ItemList of Events with local-offset start times); all outside text `html.escape`d and the JSON-LD's
`<` escaped. Each map panel links "Step-by-step guide for <place> →". (2) The homepage's visible **FAQs** (`#faq`,
answer-first `.faq-item` h3 + p) and a plain list of every place page ("How to take part"); **`scripts/sync_seo.py`** writes the `<head>`
JSON-LD (WebSite, Organization, Dataset with its downloads, FAQPage of exactly the visible questions) between
`seo:ld` markers and the list between `places` markers — edit the questions, run it; `PlacePages` fails on drift.
(3) `site/robots.txt` (every crawler welcome, AI ones named) and `site/llms.txt` (what the site is, where the data
is, how to cite). README opens with the answer and ends with FAQs. Keep new copy answer-first, short, factual.

**The two federal places' names (Dec 2026, per request):** `us` is "Federal agencies" and `usa` is "Congress" (they were
"USA (Federal)" and "U.S. Congress", easy to mix up), each with a one-line example wherever it's listed: `PLACE_HINTS`
in `scraper/main.py` (the "How to take part" list, via `sync_seo.py`) and the same words in the page's `PLACE_HINTS`
(under the name in the panel): "Public comment on proposed rules, e.g. EPA, FAA" / "Committee hearings, e.g. House
Judiciary". Older notes below say "USA (Federal)" / "U.S. Congress" for these. **U.S. Congress (Nov 2026), code `usa`** (Govbot's code for federal bills, so agenda bills pick up Govbot's titles;
`us` stays the Federal Register's comment periods; `fedRank` / `rank` put `us` then `usa` first). `fetch_usa`, our own
scraper, no key: the Senate's `hearings.xml` (`parse_senate_hearings`; one request; "No committee hearings" rows
skipped; details link = senate.gov's hearings page) and the House Clerk's committee repository: the week calendar
(`parse_house_week`, `HOUSE_WEEKS` = 4 weeks ahead) lists EventIDs, and each meeting page's official "Download Meeting
XML" button (an ASP.NET form posting back to the page; `_house_meeting_xml` posts it with the page's hidden fields) gives
the public-domain meeting XML (`parse_house_meeting`: a subcommittee names its parent via `parent-name`; building codes
spelled out, `HOUSE_BUILDINGS`; status C/P = canceled, P titled "Postponed:"; bills from the meeting's govinfo document
links, `BILLS-119hr2347…` → `HR2347`, plus any in the title). Bill links go to congress.gov's bill page
(`congress_bill`, `congress_number`). `JURISDICTIONS["usa"]` carries `how_to` (the schema's jurisdiction entries
may now) and `full_list_url` = congress.gov's committee schedule. The page shows it as the "Congress" chip (US flag),
"Follow Congress (RSS)", "Find your members of Congress ↗", "Contact your members"; its place page is
`places/congress.html` (own answer: contact your representative and senators; statements for the record where a
committee takes them). Rows now show the meeting's subject (`.h-subject`, 3 lines) for Chicago, Congress and Open
States records — not our IL/WA/MA/AK scrapers, whose titles are often just "Meeting materials at: <link>".
Fixtures: `raw/senate_hearings.xml`, `raw/house_week.html`, `raw/house_meeting_118863.xml` / `_119601.xml`;
tests `CongressHearings`.

**Readability + taking part (Nov 2026, per request).** (1) **Status pills are circled by hand, never filled**: Canceled,
Comment due, Public comment open, "N upcoming" and the witness-slip "Closes" chips get a thick, loose marker loop in their
colour (`--pc` → `--ring`, deepened 62% toward ink on light paper) drawn around the words: `::after` masked by
`--z-ring` (an SVG loop + lighter second pass, non-scaling stroke, squarish ends, the stroke starting along the top so it
never crosses a letter), ink text on paper. (2) **How-to texts** in
`site/participation.json` were rewritten answer-first ("what you do"), with no comparisons to Illinois or other
states; `tips` (top level) are four general tips shown in every place's panel and page. (3) A bill with no link of its
own takes its official page from Govbot's record (`enrich_from_govbot` fills `url`); a bill with no link at all is a
plain chip, never `#`. (4) No "via govbot" links. (5) Every hearing row has **"Add to my calendar (.ics)"**
(`downloadIcs`: built in the browser from the row, times converted to UTC with `Intl`, `zonedUtc`; untimed and federal
deadlines are all-day; no end time; no extra files). (6) **Participation links say what they do, with ↗**: rows link
the place's participation tool (`takePart`, `ACT_LABEL`: "Sign in to testify ↗", "File a witness slip ↗", "Request to
speak ↗", "Submit written testimony ↗"…) only when `participation.json` gives a `participate_url` (the official page
is itself the form: ak az ca co ct fl id il in ia me mo mt nv or wa us); federal rows link the rule's own
Regulations.gov comment form ("Submit a comment ↗"; "Read the rule ↗" is the Federal Register page), Chicago rows its
meeting notice. The panel button is that tool, else "Official legislature site ↗" (Chicago: "How public comment
works ↗", Congress: "Find your members of Congress ↗") — never a homepage dressed up as a comment form. Place pages
follow the same rule (`PART_LABEL`). (The per-row "How to take part in this hearing →" link was removed, per request: the panel already links the
place's step-by-step guide.) A row with no page of its own links its source calendar (`calendar_url`, "Source: … ↗"). A place's form shows only
where it fits: bill-based forms (`BILL_FORMS`: Request to Speak, witness slip, appearance form, position letter) only on
hearings that list bills; Iowa has no `participate_url` (its Public Hearings page covers only its bill hearings, not
committee meetings like the Revenue Estimating Conference). The place-wide calendar link reads "Add all <place> hearings to my calendar (.ics)".

**Iowa public hearings (Nov 2026, per request: "that is what this page is about").** `parse_ia_public_hearings` reads
legis.iowa.gov's own Public Hearings list (`IA_HEARINGS`, one table, one row per hearing; the page never closes its
`<tbody>`, so it reads to `</table>`): date/time (Central), room, the bill (linked to Iowa's BillBook page), the subject,
the hearing's own notice (`details_url`, "Hearing notice ↗") and, while sign-up is open, its own "Signup / Comment" form
(`witness_slip_url` → "Sign up or comment ↗" + "Public comment open"). id `ia-hearing-<meetingID>`. Iowa's ordinary
committee meetings still come from Open States: `OS_SKIP` (il wa ma ak chi us usa) is what Open States is ignored for,
so a place can have both, and an Open States run prunes only its own (`-os-`) archive files. Fixture
`raw/ia_public_hearings.html`; tests `IowaPublicHearings`. The "Hearing" kind pill is circled too (blue, `--z-c1`).

**Place pills in "All upcoming" (Nov 2026; the "Places" row in a picked place's panel was removed Dec 2026, per
request).** `placePills` builds the "Jump to" row: a pill jumps to its place's group. With no place in the address, the
page opens **Illinois** (`start` → `pick("il")`). Pinned at the top of the panel (`.mp-jumpwrap`, sticky), short with its own thin scrollbar
on wide screens (`.mp-jump` max-height 118px), one swipeable row on phones. `upcomingByPlace` gives both the same order
and colours (`zc(gi)`).

**New York public hearings (Nov 2026).** `parse_ny_public_hearings` reads the Legislature's joint Public Hearing Calendar
(`NY_HEARINGS`, nyassembly.gov/leg/?sh=hear; posted all year): each `ul.hrg-info-list` gives committees + chairs (several =
joint), subject, place, time and the hearing's own notice page (`details_url`, "Hearing notice ↗"; the notice PDF says
how to testify). Dates have no year: the calendar's release date (`#hdr-date`) supplies it (a January hearing on a
December calendar is next year). id `ny-hearing-<N>`. New York's committee meetings still need an Open States key.
Fixture `raw/ny_public_hearings.html`; tests `NewYorkPublicHearings`. Other states checked (Nov 2026): most have no
public-hearing list apart from their committee calendar; candidates for later are Oregon's keyless OData
(`CommitteeAgendaItems` with MeetingType "Public Hearing"), Connecticut's per-hearing notices (unreachable from the
sandbox), Vermont's announcements (free text), Nebraska's hearing schedule. Hawaii and the NY Senate site answer 403,
Maryland's witness sign-up needs a login, and Texas's comment API needs a token + reCAPTCHA — all left out.

**Oregon from its own open data (Nov 2026).** `parse_or_meetings` / `fetch_or` read api.oregonlegislature.gov (keyless
OData, the records OLIS shows): `CommitteeMeetings` (from today; each has its own `AgendaUrl` → `details_url`, "Hearing
agenda ↗"), `Committees` per session (name, `HouseOfAction` H/S/J → chamber) and `CommitteeAgendaItems` (type: "Public
Hearing" items make the subject start "Public hearing: …"; `MeasurePrefix`+`MeasureNumber` → bills linked to OLIS's
measure page; the first line of each item's `Comments` → up to 4 topics). "Invited speakers only" is said once at the
end, "(invited speakers only)", and such a row gets no testify link. id `or-<session>-<committee>-<yyyymmddhhmm>`. Open
States' Oregon scraper found nothing, so `or` is in `OS_SKIP` and out of `OS_STATES`. Oregon's participate link is its
how-to-testify page, so participation.json's `participate_label` ("How to testify") overrides the generic wording (page
and place pages). Fixtures `raw/or_meetings.json`, `or_committees.json`, `or_agenda_items.json`; tests `OregonMeetings`.
**Warnings:** a broken Open States scraper logs a plain line each run and warns only at 3 runs in a row (one warning per
broken place). As of Nov 28, 2026: nm (www.nmlegis.gov has no DNS record; the upstream scraper still uses it), wv and vi
(their sites time out from GitHub), ct (its FTP committee list refuses connections) — all upstream, shown from saved
data meanwhile. Workflows use actions/checkout@v6 and setup-python@v6 (Node 24).

**Every hearing shown can be checked (Nov 2026, per request).** `has_official_link`: a hearing needs its own page, a
form, or its source calendar; Open States records and saved copies without any are dropped (Connecticut's saved
meetings from before the link rules had none, so Connecticut shows nothing until its scraper works again — e.g. "IOREBTA
Housing Advisory Committee Meeting (ZOOM1)" looked unexplained). When a place's scraper broke and its meetings are saved
copies, its jurisdiction entry carries `last_confirmed` (from `data/_status.json`), and the panel says "We couldn't read
<place>'s legislature site on the latest refreshes, so these meetings were last confirmed <date>" (`.mp-stale`).

**Connecticut from its own calendar feed (Nov 2026).** `parse_ct_events` / `fetch_ct`: one request to
`CT_EVENTS` (cga.ct.gov/basin/api/v1/calendar-events/, no committee code = every event on the Calendar of Events; the site
sends an incomplete certificate chain, which `fetch_text` completes like a browser). Kept: `mtg_for` "Committee" and
public hearings (`mtg_type` PHR/PHC → subject "Public hearing"); skipped: "Organization"/"Legislator" building events
(flag raisings, press conferences). Wall-clock time from `str_date` (the `start` field's "Z" isn't UTC). Committee = title
minus its room tag ("(1B-ZOOM)"); location = Room + building (`CT_BUILDINGS`) + the event's location. Link: the meeting's
agenda PDF once posted (`url` → `details_url`), else the public Calendar of Events page (`CT_CALENDAR`, as
`calendar_url`) — never the feed. Connecticut's committees are joint. Its testify link shows on public hearings only
(`takePart`). id `ct-cal-<id>`. `ct` is in `OS_SKIP` and out of `OS_STATES`. Found with a temporary probe workflow run on
GitHub (the sandbox can't reach cga.ct.gov), since removed. Fixture `raw/ct_calendar_events.json`; tests
`ConnecticutCalendar`.

**Hearings that say what they are (Nov 2026, per request: "CPC-JUD-TRN / 329 VIA VIDEOCONFERENCE doesn't say anything").**
Open States records pass through `readable` (all-capitals names and rooms → title case; acronyms of ≤4 letters not in
`_SHORT_WORDS`, and vowel-less codes like IOREBTA, stay; small words lower-case; mixed case untouched) and `tidy_place`
("VIA VIDEOCONFERENCE" → "· also by videoconference"; a bare Hawaii room number → "Room 329, Hawaii State Capitol,
Honolulu"; "Canceled!" in a room → status canceled, removed from the room). Hawaii names a joint hearing by committee
codes: it reads "Joint hearing of committees CPC, JUD and TRN", and a notice named "…_INFO" gives the subject
"Informational briefing (the hearing notice has the agenda)". Hawaii's site answers 403 to us (and to GitHub's
servers), so its notices can't be read for full committee names — not worked around, not guessed. Tests `ReadableHearings`.

**What a meeting is about, from its own agenda (Nov 2026, per request).** `add_agenda_subjects` (each refresh, after
enrichment): every upcoming meeting with no subject whose own link is a document or page (never a feed, never federal)
has it read once (`agenda_text`: PDFs through `pdf_text`/pdftotext, pages as visible text without scripts, menus,
headers and footers), and `parse_agenda_subject` takes the topics after the agenda heading ("AGENDA", "Agenda:",
"Scheduled Items"): the first item's style (number, Roman, letter, bullet) is the top level, so Arkansas's A. B. C.
topics win over the 1. 2. 3. presenters under them (sub-items only when there are fewer than two top items),
wrapped lines joined, dotted leaders and "[Exhibit …]" dropped, routine items (`AGENDA_ROUTINE`: call to order, roll
call, minutes, adjournment, public comment …) and lines that only name a presenter ("Jim Hudson, Secretary, …",
`AGENDA_SPEAKER`) left out, each topic ≤110 characters, at most 4 — plus Rhode Island's
"SCHEDULED FOR …" business and Colorado's "Hearing Item" labels. No agenda heading → nothing (a memo or a page's menus is
never read as a subject). The row's subject becomes "On the agenda: …". Cached in `data/_agendas.json` (address →
[subject, public-testimony flag], read date), re-read after `AGENDA_FRESH_DAYS` (3), at most `AGENDA_MAX_READS` (150) per
refresh, 6 at a time; an unreadable document is retried next run. Hawaii's notices (e.g. the automated license plate
readers briefing) can't be read: capitol.hawaii.gov's Cloudflare firewall answers "Sorry, you have been blocked" (403) to
plain requests *and* to a real Chromium browser, from this sandbox and from GitHub's servers (tried Nov 29, 2026 under the
loosened rule). That is an outright block, not a challenge, so Hawaii stays as it is; the way in is asking the
Legislature's webmaster to allow the refresh. A title that only repeats the committee
name counts as no subject (Minnesota). Fixtures `raw/agendas/*.txt` (AR AZ CO CT GA RI SC VA); tests `AgendaSubjects`.

**DC, Michigan, the Northern Mariana Islands and North Carolina from their own sites (Nov 29, 2026).** Found by checking
every place with no hearings in a real browser, one by one (per request). `parse_dc_hearings` / `fetch_dc`: the DC
Council's Hearings Management System is a JavaScript page that loads each month from a keyless JSON endpoint
(`DC_CALENDAR_API`, POST `{"month","year","committeeId":0,"searchText":""}`, the page's own request; 3 months per
refresh); each hearing links its own page (`/Hearings/hearings/<id>`) and hearings/roundtables/oversight hearings their
own "Register to testify" form (`witness_slip_url`, "Register to testify ↗" in `takePart`); topics with a
`legislationNumber` become bills (B26-0259 → B260259). `parse_mi_meeting_list` / `parse_mi_meeting` / `fetch_mi`:
legislature.mi.gov's Committee Meetings page and each meeting page (room, time, agenda bills with their one-line
descriptions); plain HTML — house.mi.gov answers 403, this site doesn't. `parse_mp_upcoming` / `parse_mp_event` /
`fetch_mp`: cnmileg.net's "Upcoming Events" and each event page (time, place, its Notice & Agenda PDF = `details_url`, so
the agenda reader fills the subject); floor sessions skipped; Open States' mp scraper (cloudscraper) stays off.
`parse_nc_calendar` / `fetch_nc`: ncleg.gov's Legislative Calendar; committee/commission meetings link their own
`/LegislativeCalendarEvent/<id>`; floor sessions skipped. ids `dc-`, `mi-`, `mp-`, `nc-cal-` (and `oh-`, `pr-senado-`, below); all are in `OS_SKIP`
(nc left `OS_STATES`). Fixtures `raw/dc_hearings.json`, `mi_meetings.html`, `mi_meeting_6211.html`, `mp_home.html`,
`mp_event_9486.html`, `nc_calendar.html`; tests `MorePlaces`. A CSV/JSON/XML export link (`?export=csv`, `.csv`) counts
as a feed (North Dakota's saved meetings linked one).
Still empty, checked Nov 29, 2026: out of session with nothing posted — tx ("No meetings have been scheduled"), de, mo, ks,
md, nv, id, nd (no December events yet), ca (Senate feed `api/dailyfile/fullcalendar-events` has only deadlines until
session), in (its site's own keyless service `iga.in.gov/api/getUpcomingMeetingsWithDetails?session_lpid=session_2027&
interim_session_lpid=session_2026&filtered_date=<day>` answers with no meetings; session names from `/api/getSessionYears`;
build a reader once it lists one); blocked — fl (House "Request Rejected" WAF, Senate times out, also from GitHub), vi
(Cloudflare "verify you are human" challenge, also in a real browser), hi (Cloudflare block); down — nm (www.nmlegis.gov
doesn't resolve, from here or GitHub), wv (times out from GitHub).

**Vermont from its own committee agendas (Dec 2026).** Open States' Vermont scraper stopped at the 2027-28 session
("Session(s) 2027-2028 Session were reported … but were not found"), so `fetch_vt` reads legislature.vermont.gov itself:
the Scheduled Committee Meetings page (`VT_MEETINGS`, `parse_vt_committees`: every committee's page id), one committee's
Previous Meetings page for the session's `sessionId` (`parse_vt_history_page`, which also gives the committee's full name and
room), then each committee's keyless JSON (`VT_HISTORY`, `loadHistoryByCommittee`, the table's own request), which also holds
agendas already posted for coming days: one row per agenda item. `parse_vt_history`: a meeting is one `MeetingID` (a
committee's day) on or after today; floor, meals, breaks, caucuses and "Committee Discussion" aren't its business
(`_VT_ROUTINE`; a day of only those is skipped); time = its earliest business item; subject = the other items; bills
"H.141" → H141 with their titles, linked to `/bill/status/<session>/H.141`; link = `/committee/meeting-detail/<session>/<page>/<id>`;
a "Public hearing" type starts the subject "Public hearing:". Sessions are named by their even year (2027-28 = 2028); in
a December of an even year the next session is read too. The room is fetched only for committees with meetings ahead (~66
requests a refresh, 0.3 s apart). id `vt-<session>-<page>-<MeetingID>`; `vt` is in `OS_SKIP`, out of `OS_STATES`, in the
workflow's `--jurisdictions`. Fixtures `raw/vt_meetings.html`, `vt_meeting_history.html`, `vt_history_appropriations.json`
(2025 days); test `MorePlaces.test_vermont_committee_agendas`. On Dec 26, 2026 no 2027 agendas were posted yet (session
opens Jan 6, 2027).

**Ohio and the Puerto Rico Senate (Nov 29, 2026, second look).** `parse_oh_meetings` / `parse_oh_bill_titles` / `fetch_oh`:
the Ohio House and Senate sites are built on the Legislature's keyless service (`OH_API`, search-prod.lis.state.oh.us/
api/v2/general_assembly_136/): `committees/meetings/<house|senate>/<today>` = pending meetings (date, 24-hour time, room,
canceled, `agenda_summary` of bills "Am. Sub. H. B. No. 603" → HB603 and appointees "Name - Board" → "Confirmation
hearings for N appointees"), `committees/` for names, `legislation/` (one ~6 MB list) for each bill's short title. Each
meeting links its chamber site's page `/committees/<slug of name>/meetings/<meeting_id>` (all 40 checked); bills link
`/legislation/136/<id>`. (The service's notice PDFs sit under /api/, so they'd count as feeds; the meeting page is the link.)
`parse_pr_upcoming` / `parse_pr_event` / `fetch_pr`: senado.pr.gov's home page "Calendario Legislativo" lists upcoming
events (only upcoming ones); each `calendariolegislativo?id=N` page gives Categoría, Comisión, Lugar, Descripción. Spanish
as published; the kind gets an English label first ("Public hearing (Vista Pública)"). Measures use Puerto Rico's own
abbreviations (P. del S. 1525 → PS1525, R. del S. 429 → RS429, R. C. de la C. 428 → RCC428), no link (SUTRA's pages use
internal ids), description = the quoted text, cut at 220 characters. The PR House site answers 502. Fixtures
`raw/oh_meetings_house.json`, `oh_meetings_senate.json`, `oh_committees.json`, `pr_senado_home.html`, `pr_senado_733.html`.

**Local governments on Legistar: Cook County and Cleveland (Nov 29, 2026, step 2 of the plan).** One reader for any
city or county that runs Legistar: `LEGISTAR` (code → client, name, time zone, the building a bare room name is in),
`fetch_legistar` → its keyless data service (`webapi.legistar.com/v1/<client>/events`, the next `LEGISTAR_DAYS` (45), then
each meeting's `eventitems`, at most `LEGISTAR_MAX` (60) meetings), `parse_legistar_events` / `parse_legistar_items` /
`legistar_subject`: committee = body name, link = the meeting's own `MeetingDetail` page, subject = the meeting comment
minus broadcast/notice boilerplate (`_LG_NOISE`), bills = agenda items with a file number (not "Item"/"Notice" filings),
each with its title (≤220) and own `LegislationDetail` page; id `<code>-lg-<EventId>`. Codes may now be four letters
(`cook`; both schemas' pattern is `^[a-z]{2,4}$`). Their place entries live in `JURISDICTIONS` with `how_to` from each
one's own rules page (Cook County: register with the Board Secretary 24 hours ahead via each meeting's own form, email
cookcounty.board@cookcountyil.gov, or a Record of Committee Witness; Cleveland: register noon Wednesday–2 p.m. Monday,
10 speakers, 3 minutes, at regular Council meetings only, so its "Register to speak ↗" shows only on "City Council"
rows). Jurisdiction entries now carry `participate_url` / `participate_label` when set. On the page, `LOCAL` (chi, cook,
cle) gives each its short chip name, state flag and "Follow this city/county"; local places' panel button reads
"Official meetings calendar ↗" when there's no form; place pages say "meeting" and use `LOCAL_ACTION`. Keyless Legistar
clients found Nov 29, 2026 (candidates, each needs only a LEGISTAR line + how_to): seattle, boston, denver, austintexas,
phoenix, cityofdallas, sanjose, columbus, charlottenc, milwaukee, baltimore, oakland, pittsburgh, kansascity, sacramento,
nashville, lacounty, kingcounty, alameda, santaclara; nyc and phila need a token; houston, sandiego, indy, atlantacityga,
stlouis, tucson, albuquerque, cityofmadison answer errors; Detroit isn't on Legistar. Fixtures `raw/cle_events.json`,
`cle_eventitems.json`, `cook_events.json`; test `MorePlaces.test_legistar_local_governments`. **Seattle, Boston, Denver and Austin city councils (Dec 2026, per request)**: four more `LEGISTAR` lines (`sea`,
`bos`, `den`, `atx`; workflow `--jurisdictions`, `OS_SKIP`, the page's `OFF_MAP` and `LOCAL`), each with `how_to` from the
city's own public-comment page (seattle.gov/council/meetings/public-comment; boston.gov "How to testify at a City Council
hearing"; denvergov.org Denver City Council "Public Input"; austintexas.gov "Participate in a City Council meeting").
A `LEGISTAR` line's optional fifth item says which of its bodies are the council and its committees (city calendars also
hold boards and commissions): `{"only": pattern}` or `{"skip": pattern}` (`legistar_wanted`, applied before agendas are
fetched). Seattle's and Denver's rooms already name the building (no default added). "Not meeting" (Denver), and a body name
saying "canceled" (Oakland), count as canceled. **Eight more (Dec 2026, per request):** Milwaukee (`mke`; its site says only
that meetings are open to attend, so its how-to says exactly that), Phoenix (`phx`), Dallas (`dal`), San José (`sjc`),
Oakland (`oak`), Nashville (`nash`), Sacramento (`sac`), Kansas City (`kc`, committees: where testimony is taken), how-to
from each city's own pages or its clerk's agenda PDFs; a participate link only where that page is itself the form or the
rules (Phoenix's Request to Speak guide, Nashville's public comment page, Sacramento's Public Participation Hub). Left out:
Columbus, Charlotte, Pittsburgh (their sites answer 403 to automated readers, and their agendas don't say how to take part)
and Baltimore (its testimony page is empty). Test `MorePlaces.test_legistar_leaves_out_other_boards`.

**Chicago Board of Education, Chicago Transit Board, Chicago Park District (Nov 29, 2026).** `parse_cps_list` /
`parse_cps_meeting` / `fetch_cps`: cpsboe.org's /meetings and /committees upcoming lists (`dl.calendar`) and each meeting's
own page (h1 name, `h2.datetime` with the year, the address, and the 24-hour speaker sign-up window → subject "Sign up to
speak from … until …; a lottery then picks the speakers"); ids `cps-meetings-N` / `cps-committees-N`. `parse_cta_notices`
/ `parse_cta_board_dates` / `fetch_cta`: transitchicago.com's notices table (date/time incl. "8:30 A.M.", name, place,
each meeting's own Meeting Notice / Agenda PDF; a "(Rescheduled …)" row folds into its meeting, whose own notice wins) plus
the board page's regular board dates not yet in the table (no time until posted; `calendar_url` = the board page). The CTA
takes public comment only at the full Board meeting, so "How to sign up to speak ↗" shows only on "Chicago Transit Board"
rows. The Park District is one `LEGISTAR` line (`cpd`, chicagoparkdistrict; nothing upcoming posted on Nov 29). how_to for
all three from their own rules pages (CPS participation guidelines; CTA public comment process; Park District "Speaking at
Board Meetings"). Page `LOCAL`: "CPS Board", "CTA Board", "Chicago Park District", kind "board" ("Follow this board").
Fixtures `raw/cps_meetings.html`, `cps_meeting_4463.html`, `cps_committees.html`, `cps_committee_5486.html`,
`cta_notices.html`, `cta_board.html`; test `MorePlaces.test_chicago_school_and_transit_boards`.

**Each bill once, its description beside its number (Nov 29, 2026, per request).** `tidy_bills` runs on every hearing
before archiving: repeated bill ids merge (first kept, missing title/link filled in), a subject piece "<bill number> –
<description>" (or "HB 6207: …") moves onto that bill and out of the subject (`_BILL_LEAD`; a lowercase piece after it
continues that bill's description), and `_bills_from_prose` does the same for Congress's "S.462, to provide for …,
S.791, to …" (stopping at the next bill, "and the nominations" or a nominee's name; the subject keeps "Business meeting
on the bills below and the nominations of …") and Guam's "Resolution No. 238-38 (COR) – “Relative to …”" (subject
"Presentation of Resolution No. 238-38"). DC and Michigan put each bill's own name/description on the bill (`title`),
not the subject. The page already shows `govbot_title || title` beside each chip. A sentence that only mentions a bill
("Hearing on SB 5 and broadband") is left alone. Tests `MorePlaces.test_each_bill_once_with_its_description`. **Each description
said once (per request):** the page's `billList` puts bills with the same description in one row (New Jersey's
matching A/S bills, Congress's "bills to improve … giant sequoias") and says an opening several share once, as a small
heading over them (`.bill-group`: Michigan's "Financial institutions: credit unions", each bill keeping its own
remainder); the data keeps every description whole. On Nov 29, 2026: 10 hearings with identical descriptions, 3 with a
shared opening.

**Topic filter (Dec 2026, per request).** A row of toggle chips above the map ("Topics": All topics, then every Govbot
topic with an upcoming hearing, by count; several at once = any of them; one swipeable row on phones; `buildTopics`).
Each hearing's `topics` come from the scraper (`add_topics`, after enrichment, before `assemble`): its bills' Govbot
topics plus Govbot's keyword topics found, as whole words, in its committee, subject and bill titles. The keywords are
`scraper/topics.json`, a copy of Govbot's `scripts/dashboard_tags.json` (refresh it when Govbot's changes), plus this site's own `committee_keywords` (words in a committee's name that say its topic: Finance, Ways and Means, Human Services, Public Safety…; matched against the committee name only). Every keyword also matches with an -s, -es or -ness ending (Homelessness). **Not only policy topics (Dec 2026, per request):** `hearing_topics` in `topics.json` (this site's own) says what
kind of meeting it is when it isn't about a policy: floor sessions, caucuses, Capitol events (advocacy days, receptions,
runs), press conferences, ceremonies, council & board meetings, plus veterans & military, agriculture & food, economy &
business, energy & utilities, tribal affairs, rules & ethics, appointments, parks & recreation, civil rights. A committee
named just "Senate", "House", "Assembly" or "Legislative Day" is a floor session ("<group>'s Legislative Day" is a
visitors' event). On Dec 26, 2026, 355 of 381 hearings had a topic. `topics` is
not archived (worked out every run). The index gives each hearing's topics as a third item (indexes into the index's
`topics`), and each hearing row shows its topics as tags under the committee (`.h-topics`, once per hearing; the bill
lines no longer repeat their own Govbot tags), so the page recounts the map, chips, "All upcoming" and the intro without fetching anything
(`tally`, `applyTopics`); a place's list and "All upcoming" show only matching hearings (`hasTopic`; cards cached per
place + topics) under "Only hearings on … · Show every topic" (`topicNote`). **Picking a topic** turns the panel into the list of places with hearings on it ("Where there are hearings on
Transportation", each with its count; `showIntro` reads the topics), and on the map those places **pulse** (a wide green
line fading in and out, `.mp-lines .is-pulse`, opacity only; paused off screen; still under reduced motion) and show their
count ("CO · 1"; the More locations chips get a count and a pulsing ring, `.is-hit`). Places with none on the picked topics **drop out of the
map** (Dec 2026, per request): no letters, a faint grey line instead of green, the sketch layer hidden, cities faded without
names, and none of them can be picked (`.is-dim`, `aria-disabled`, `tabindex=-1`); their chips under the map are greyed and
`disabled`, and a **"Clear filters"** button (`#mp-clear`) shows beside "More public hearings:". Clearing the topics goes back to the
last place picked (`lastPlace`, Illinois at first). On Dec 25, 2026, 157 of 381 hearings had a
topic. Test `MorePlaces.test_topics`.

**Search every hearing (Dec 2026).** A box in the hero (it pins under the header once scrolled past, compact, `pinSearch` / `.hh-search.is-pinned`; its slot keeps its height and `--pin-h` moves the sticky place pills and panel down; per request, so search is always in reach) ("Search every hearing") and a results page, `search.html?q=…`
(`&f=open,week,state,congress,federal,local` for the filter chips), both run by `site/assets/search.js` + `search.css`
(plain JS, no libraries). The index is `site/hearings-data/search.json`, written by `search_index()` with the place files
(`write_place_data`), one row per hearing in short keys (`p` place, `i` id, `d` date, `w` the date chip, `c` committee,
`s` subject ≤240, `l` room, `b` [bill id, short title], `o` open for comment, `x` canceled, `k` comment deadline, `u` its own
link, `z` time zone when it differs from the place's, `f` a federal comment period the page doesn't list, so the result opens its Federal Register page, `n` a federal paperwork review, ranked at half) plus two folded word lists (`h` committee and bill numbers, ranked
higher; `t` subject, bill titles and topics, room); a place's name and code are said once in `places`. `fold()` in Python
and JS must match (U.S. → us, accents dropped, anything but a-z0-9 a space). Every open federal comment period is searchable (Dec 2026), not just the 7 rules and 2 notices per kind the page lists: `hearings-data/search-federal.json` (~980 rows, ~110 KB gzipped, written by `write_place_data` from the full Federal Register list) loads right after `search.json` and replaces its federal rows when it lands (`load(base, onFull)`), so state and local results never wait on it. The main page fetches nothing for search until
the box is focused, typed in or "/" is pressed, then loads the script, its CSS and the index. Matching: every word must
match (any order) as a whole word, a word start (3+ letters) or one typo (5+ letters, never a number); a run of short letter
words before a number is a bill number (H.B. 1234 = hb1234); a few synonyms (hearing/meeting, testimony/testify/comment);
little words (in, of, the…) dropped unless alone. Past days are left out by each place's time zone, like the page.
Results: the dropdown shows the best 6 and "See all"; the page groups by place (best match, then soonest), 5 each with
"Show all N", jump chips, "Did you mean" (two edits, only if it finds something) and example searches that find something
today. Matches are `<mark>`ed from text nodes. A result opens `index.html#hg-<code>/<hearing id>`: `openFromHash` picks the
place and `showHearing` outlines its row (`data-hid`), or shows it on its own under "From your search" when it's past the
panel's first 7. Keyboard: "/" focuses, ↑/↓ move through results (a pending debounced draw is flushed first so it can't
redraw under the focus), Esc clears. Recent searches: `localStorage` `ph-recent-searches`, 5, clearable. `search.html`
carries a copy of the page's `--z-*` tokens and theme script (keep them in step) and gets the shell from
`scripts/sync_shell.py`, which now writes both pages. Tests: `MorePlaces.test_search_index`, `scripts/test_search.js`.
