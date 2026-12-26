# 🏛️ Govbot Public Hearings

**Govbot Public Hearings lists upcoming state legislative hearings, Chicago City Council meetings and federal rules open for comment, each with the official way to testify or comment.** Every hearing comes from the government's own website, refreshed every 12 hours, and the data is free to download (CC BY 4.0).
Free, open source, nonpartisan. Built on [Govbot](https://getgovbot.org/), Chi Hack Night's open civic data.

[![Live site](https://img.shields.io/badge/live_site-publichearings.getgovbot.org-0B7D45?style=flat-square)](https://publichearings.getgovbot.org/)
[![Refreshed](https://img.shields.io/badge/refreshed-every_12_hours-E5B94E?style=flat-square)](.github/workflows/refresh.yml)
[![Tests](https://img.shields.io/github/actions/workflow/status/frankies2727/govbot-public-hearings/test.yml?branch=main&label=tests&style=flat-square)](https://github.com/frankies2727/govbot-public-hearings/actions/workflows/test.yml)
[![RSS](https://img.shields.io/badge/follow-RSS-F78200?style=flat-square&logo=rss&logoColor=white)](https://publichearings.getgovbot.org/hearings.xml)
[![Built on Govbot](https://img.shields.io/badge/built_on-Govbot-1B1A17?style=flat-square)](https://github.com/chihacknight/govbot)

### 👉 [publichearings.getgovbot.org](https://publichearings.getgovbot.org/) 👈

<a href="https://publichearings.getgovbot.org/"><img src="docs/readme/hero-light.jpg" alt="The site's hand-drawn hero: 'Have your say. Government isn't just something you watch, you can participate', with pencil fireworks, the count of upcoming hearings and jurisdictions, and Jump-to pills for each state" width="100%"></a>

## ⚡ The short version

- 📅 **What's coming up.** Committee hearings in the weeks ahead, plus federal rules open for comment.
- ✍️ **How to take part.** Every hearing links the official place to weigh in: a witness slip, a sign-up to testify, or a comment form.
- 🔎 **Search everything.** One box finds any upcoming hearing or comment period by committee, topic, bill number (HB 1234 or hb1234), place or room, typos forgiven. [Try it](https://publichearings.getgovbot.org/search.html?q=housing).
- 🗺️ **Every state covered.** Pick any of the 56 jurisdictions on the map to see how it takes public input, even where we don't list hearings yet.
- 📡 **Follow anything by RSS.** One feed for everything, or one per state, bill or hearing.
- 🧾 **Never made up.** Every hearing comes from the legislature's, city's or Federal Register's own site and links back to it.
- 📦 **Yours to take.** Every meeting kept in git, plus CSV spreadsheets and calendar files to download.

## 🗓️ Where the hearings come from

| | Jurisdiction | Source | How people weigh in |
|---|---|---|---|
| 🇺🇸 | **USA (Federal)** | [Federal Register API](https://www.federalregister.gov/developers/documentation/api/v1) | Comment on Regulations.gov |
| 🌽 | **Illinois** | [ilga.gov](https://ilga.gov) | File a witness slip |
| 🌲 | **Washington** | [leg.wa.gov](https://leg.wa.gov) | Committee sign-in (testify or note a position) |
| 🦞 | **Massachusetts** | [malegislature.gov](https://malegislature.gov) | Submit written testimony |
| 🏔️ | **Alaska** | [akleg.gov](https://akleg.gov) | Public opinion message |
| 🏙️ | **Chicago City Council** (our first city) | [City Clerk eLMS API](https://api.chicityclerkelms.chicago.gov/swagger.json) | Written comment by each meeting's deadline (its Notice says where) |
| 🌽 | **Iowa public hearings** | The Legislature's own [Public Hearings list](https://www.legis.iowa.gov/committees/publicHearings) | Sign up or comment on that hearing's own form while it's open |
| 🗽 | **New York public hearings** | The Legislature's own [Public Hearing Calendar](https://nyassembly.gov/leg/?sh=hear) (Senate + Assembly standing committees) | Each hearing's notice says how to testify or send written testimony |
| 🌲 | **Oregon** | The Legislature's own [open data](https://api.oregonlegislature.gov/odata/odataservice.svc/) (the records OLIS shows) | Each meeting's agenda; the Legislature's how-to-testify page |
| ⚓ | **Connecticut** | The General Assembly's own [Calendar of Events](https://www.cga.ct.gov/calendarofevents.asp) data | Written testimony for public hearings |
| 🏙️ | **District of Columbia** | The Council's own [Hearings Management System](https://lims.dccouncil.gov/Hearings/) | Each hearing's own "Register to testify" form |
| 🌊 | **Michigan** | The Legislature's own [Committee Meetings](https://www.legislature.mi.gov/Committees/Meetings) list | Testify in person or write to the committee clerk |
| 🍁 | **Vermont** | The General Assembly's own [committee agendas](https://legislature.vermont.gov/committee/meetings/2028) | Each meeting's agenda page; testify or send written testimony to the committee |
| 🌴 | **Northern Mariana Islands** | The Commonwealth Legislature's own [upcoming events](https://www.cnmileg.net/) | Each meeting's notice and agenda |
| 🌲 | **North Carolina** | The General Assembly's own [Legislative Calendar](https://www.ncleg.gov/LegislativeCalendar) | Each meeting's own page |
| 🌰 | **Ohio** | The Legislature's own [data service](https://search-prod.lis.state.oh.us/api/v2/general_assembly_136/) behind ohiohouse.gov and ohiosenate.gov | Each meeting's page; the witness form on the committee notice |
| 🌺 | **Puerto Rico** (Senate) | The Senate's own [legislative calendar](https://senado.pr.gov/) | Written testimony (a ponencia) to the committee |
| 🌲 | **Cook County Board** | The County's own [meeting system](https://cook-county.legistar.com/Calendar.aspx) (Legistar) | Each meeting's sign-up form; written comment by email |
| 🏫 | **Chicago Board of Education** (CPS) | The Board's own [meetings](https://www.cpsboe.org/meetings) and [committees](https://www.cpsboe.org/committees) pages | Sign up to speak in each meeting's 24-hour window (a lottery picks speakers); written comments |
| 🚇 | **Chicago Transit Board** (CTA) | The CTA's own [notices, agendas & minutes](https://www.transitchicago.com/board/notices-agendas-minutes/) and [board page](https://www.transitchicago.com/board/) | [Speaker request form](https://www.transitchicago.com/board/publiccommentprocess/) |
| 🌳 | **Chicago Park District Board** | The Park District's own [meeting system](https://chicagoparkdistrict.legistar.com/Calendar.aspx) (Legistar) | [Register to speak](https://www.chicagoparkdistrict.com/speaking-board-meetings), Friday noon to Monday noon |
| 🎸 | **Cleveland City Council** | The City Council's own [meeting system](https://cityofcleveland.legistar.com/Calendar.aspx) (Legistar) | [Register to speak](https://www.clevelandcitycouncil.gov/public-comment) at regular Council meetings |
| ☕ | **Seattle City Council** | The City's own [meeting system](https://seattle.legistar.com/Calendar.aspx) (Legistar) | [Sign up to speak](https://www.seattle.gov/council/meetings/public-comment) or email the council |
| 🦞 | **Boston City Council** | The City's own [meeting system](https://boston.legistar.com/Calendar.aspx) (Legistar) | [Testify](https://www.boston.gov/departments/city-council/how-testify-city-council-hearing) in person, by video or in writing |
| 🏔️ | **Denver City Council** | The City's own [meeting system](https://denver.legistar.com/Calendar.aspx) (Legistar) | [Sign up to speak](https://www.denvergov.org/Government/Agencies-Departments-Offices/Agencies-Departments-Offices-Directory/Denver-City-Council/Public-Input) or send written testimony |
| 🎶 | **Austin City Council** | The City's own [meeting system](https://austintexas.legistar.com/Calendar.aspx) (Legistar) | [Register to speak](https://www.austintexas.gov/services/participate-city-council-meeting) on agenda items |
| 🍺 | **Milwaukee Common Council** | The City's own [meeting system](https://milwaukee.legistar.com/Calendar.aspx) (Legistar) | Meetings are open to attend; each agenda has the details |
| 🌵 | **Phoenix City Council** | The City's own [meeting system](https://phoenix.legistar.com/Calendar.aspx) (Legistar) | [Request to speak](https://www.phoenix.gov/content/dam/phoenix/cityclerksite/documents/council-support/hybrid%20council%20meetings%20-%20attendance%20options%20guide.pdf) online, by phone or at a kiosk |
| 🤠 | **Dallas City Council** | The City's own [meeting system](https://cityofdallas.legistar.com/Calendar.aspx) (Legistar) | Call the City Secretary to sign up to speak |
| 🌉 | **San José City Council** | The City's own [meeting system](https://sanjose.legistar.com/Calendar.aspx) (Legistar) | Speaker card, Zoom, or eComment |
| 🌳 | **Oakland City Council** | The City's own [meeting system](https://oakland.legistar.com/Calendar.aspx) (Legistar) | Speaker card in person or online, eComment |
| 🎸 | **Nashville Metropolitan Council** | The Metro's own [meeting system](https://nashville.legistar.com/Calendar.aspx) (Legistar) | [Public comment sign-up](https://www.nashville.gov/departments/council/public-comment-period) in person |
| 🏛️ | **Sacramento City Council** | The City's own [meeting system](https://sacramento.legistar.com/Calendar.aspx) (Legistar) | [Digital speaker slip](https://publiccomment.cityofsacramento.gov/) |
| ⛲ | **Kansas City Council** | The City's own [meeting system](https://kansascity.legistar.com/Calendar.aspx) (Legistar) | Testify at committee, or email written testimony |
| 🏛️ | **U.S. Congress** (House + Senate committees) | The Senate's own [schedule file](https://www.senate.gov/general/committee_schedules/hearings.xml) and the House Clerk's [committee repository](https://docs.house.gov/Committee/Calendar/ByWeek.aspx) (each meeting's published XML) | Contact your representative and senators; some committees take written statements for the record |
| 🗺️ | **Every other state, DC, Guam & the U.S. Virgin Islands** | Each legislature's own website, read by [Open States](https://github.com/openstates/openstates-scrapers)' open-source meeting scrapers, which we run ourselves twice a day | The state's own way to take part (on the map) |

Not yet: California, Indiana and New York's committee meetings (their scrapers need a database dump or a free API key; New York's public hearings are in), Texas (nothing posted yet), New Mexico (its site is down), Florida and the U.S. Virgin Islands (their sites block automated readers), and American Samoa (no scraper yet).

## 📦 Take the data

Every meeting is kept in [`data/`](data/) in git (one JSON file each, history included), and every refresh rebuilds
spreadsheets and calendars at [`/downloads/`](https://publichearings.getgovbot.org/downloads/manifest.json):
`hearings-all.csv`, `hearings-<state>.csv`, and `<state>.ics` to subscribe to in your calendar. CC BY 4.0. See [data/README.md](data/README.md).

## 👀 What people see

<table>
<tr>
<td width="70%"><img src="docs/readme/hearings-dark.jpg" alt="Washington's upcoming hearings in dark mode: each row has the committee, date and place, a Hearing details button and a Follow (RSS) link"></td>
<td width="30%"><img src="docs/readme/phone-dark.jpg" alt="The site on a phone in dark mode"></td>
</tr>
<tr>
<td colspan="2"><b>Upcoming hearings</b> for the place you pick, with the official "how to take part" link above them. Works on phones, in light and dark mode.</td>
</tr>
<tr>
<td width="50%"><img src="docs/readme/map-light.jpg" alt="The pencil map of the states: states with hearings coming up with their count, and Washington picked, its panel showing how to take part and its hearings"></td>
<td width="50%"><img src="docs/readme/rss-light.jpg" alt="The Follow popover: the feed address with a Copy button and one-tap Add to Feedly, Inoreader and NewsBlur buttons"></td>
</tr>
<tr>
<td><b>Pick a place.</b> Tap a state, Chicago or the federal agencies on the map.</td>
<td><b>Follow by RSS.</b> Copy the address or add it to a reader in one tap.</td>
</tr>
</table>

## 📡 RSS feeds

| Follow | Feed address |
|---|---|
| Everything | [`/hearings.xml`](https://publichearings.getgovbot.org/hearings.xml) |
| One state | `/hearings/<code>.xml`, for example [`/hearings/wa.xml`](https://publichearings.getgovbot.org/hearings/wa.xml) |
| One bill | `/hearings/<state>-<bill>.xml`, for example `il-HB1643.xml` |
| One hearing | `/hearings/hearing-<id>.xml` |

Open a feed in a browser and it shows as a readable page. Old Govbot addresses (`getgovbot.org/dashboard/hearings.xml` and `/hearings/…`) keep working: Govbot publishes copies.

<img src="docs/readme/feed.jpg" alt="A feed opened in a browser: a readable page with the feed address to copy and the list of hearings" width="100%">

## ⚙️ How it works

```mermaid
flowchart LR
  A["🏛️ Legislatures<br/>+ Federal Register"] --> B["🐍 scraper/main.py<br/>every 12 hours"]
  G["📚 Govbot bill records<br/>(titles + topics)"] --> B
  B --> C["📄 hearings.json<br/>📡 RSS feeds"]
  C -->|commit| D["▲ Vercel<br/>redeploys in ~1 min"]
  C -->|copied on every<br/>Govbot deploy| E["🏠 Govbot homepage,<br/>search + old feeds"]
```

- ⏰ **Twice a day** (07:17 and 19:17 UTC) a GitHub Action runs the scraper and commits what changed. Vercel puts it live.
- 🛟 **Fail-safe.** If a source is down, the site keeps the last good data instead of going blank.
- 🎨 **Same look as Govbot.** The header, menu, footer and styles come straight from Govbot, synced daily.

<details>
<summary><b>📁 What's in this repo</b></summary>

| Folder | What's in it |
| --- | --- |
| `site/` | The published site: `index.html`, `search.html` (search every hearing, with `assets/search.js` and `assets/search.css`), `hearings.json` (every hearing; the page itself loads `hearings-data/index.json` and one place's `hearings-data/<code>.json` at a time, and search loads `hearings-data/search.json` only once someone searches), `participation.json` (how each of 56 jurisdictions takes public input), the RSS feeds and `feed.xsl` (shows a feed as a readable page). Vercel serves it as is, no build step. |
| `scraper/` | `main.py` (standard-library Python only) plus offline tests and real saved responses. See [`scraper/README.md`](scraper/README.md) for each source. |
| `schemas/` | JSON Schemas for `hearings.json` and `participation.json`. |
| `scripts/sync_shell.py` | Copies Govbot's shared header, menu and footer into the pages. |
| `scripts/test_search.js` | Offline tests for search's matching (`node scripts/test_search.js`). |
| `docs/readme/` | The screenshots in this README. |

</details>

<details>
<summary><b>🧑‍💻 Run it on your computer</b></summary>

```bash
python3 -m http.server -d site 8000          # open http://localhost:8000
python3 scraper/test_scrape_hearings.py      # offline tests, no network
bash scraper/render-snapshots.sh             # rebuild the expected snapshot after a parser change
python3 scraper/main.py --jurisdictions il,wa,ma,ak,chi,us \
  --output site/hearings.json --rss site/hearings.xml --rss-feeds-dir site/hearings \
  --participation site/participation.json    # a live scrape
```

No installs needed: Python 3 is enough.

</details>

<details>
<summary><b>🤖 Workflows</b></summary>

| Workflow | When | What |
| --- | --- | --- |
| `refresh.yml` | twice a day + by hand | Scrapes and commits new data. Files are only replaced when the run found at least one hearing. |
| `test.yml` | every push and pull request | Scraper tests, snapshot check, every JSON/XML file parses. |
| `sync-shell.yml` | daily + by hand | Pulls Govbot's latest header and footer. |

Vercel deploys only `main`, no preview deployments, to save Vercel storage (the same as Know Your Ballot).

</details>

## 🤝 Contributing

- 🐛 **Something wrong or missing?** [Open an issue](https://github.com/frankies2727/govbot-public-hearings/issues/new) with a link to the official page.
- ♿ **Something hard to use?** [ACCESSIBILITY.md](ACCESSIBILITY.md) says what the site does for accessibility, what it doesn't yet, and how to report a barrier: email chn.govbot@gmail.com or use the "Accessibility barrier" issue form.
- 🧪 **Changing the scraper?** Run `python3 scraper/test_scrape_hearings.py` first; it needs no network.
- 📖 **Working with an AI assistant?** [`CLAUDE.md`](CLAUDE.md) has the rules and the design notes.

## 📜 License

Code: same as [Govbot](https://github.com/chihacknight/govbot). Hearing data comes from each legislature's and the Federal Register's public sites, and every record links its source.

## ❓ FAQs

**What is a public hearing?**
A meeting where a legislative committee, city council or agency hears from the public before it acts on a bill or rule. Anyone can take part, and what you say goes on the record.

**How do I testify at a state legislative hearing?**
Find the hearing, then use your state's official way to take part before it starts: a witness slip, an online sign-in, written testimony or a comment form. Each place's steps are on its own page, e.g. [Virginia](https://publichearings.getgovbot.org/places/virginia.html), [Illinois](https://publichearings.getgovbot.org/places/illinois.html), [federal rules](https://publichearings.getgovbot.org/places/federal.html).

**Where does the data come from?**
Each government's own website: our own scrapers for Illinois, Washington, Massachusetts, Alaska, Chicago and Congress; Open States' open-source meeting scrapers (run by us) for the other states; the Federal Register for federal rules. Nothing is made up; every hearing links to its official page.

**Can I use the data?**
Yes, free under CC BY 4.0: [`data/`](data/) (one JSON file per meeting, history in git), CSV and calendar files at [`/downloads/`](https://publichearings.getgovbot.org/downloads/manifest.json), and RSS feeds. AI assistants: start at [`llms.txt`](https://publichearings.getgovbot.org/llms.txt).

**Who makes it?**
[Govbot](https://github.com/chihacknight/govbot), an open-source civic data project from Chi Hack Night, Chicago's weekly civic tech meetup. Free, nonpartisan, and it takes no position on any bill.
