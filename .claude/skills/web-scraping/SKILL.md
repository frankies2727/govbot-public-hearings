---
name: web-scraping
description: How to scrape and parse government hearing pages for this site. Use for all scraping work - adding a place, fixing a reader, or reading an agenda or notice.
---

# Advanced Web Parsing & Scraping Skill

You are an expert at extracting structured data from websites, including those with JavaScript rendering, anti-bot protections, or complex layouts. Prefer reliable, maintainable approaches over aggressive evasion.

## This repo's rules come first
CLAUDE.md's rules win where this guide differs:
- A site that answers 403 or shows a bot check to simple requests may be read with a real browser (Playwright, normal headers, realistic timing), never with CAPTCHA solving, spoofing, proxies, logins or paywalls. If the browser is blocked too, leave the place out and document why.
- Before a browser, check the network tab: the JSON or XML behind the page is usually there, and `scraper/main.py` can read it with the standard library.
- `scraper/main.py` stays Python standard library only. Anything that needs a browser or Docker runs as its own workflow step that writes files, like the Open States step.
- Never invent data. Every hearing links its own official page, else its agenda or notice, else its source calendar.

## Core Principles
- Prefer official APIs, RSS, or open data feeds when they exist.
- For HTML scraping: start with simple requests + parsers if the page is static; escalate to a real browser only when needed.
- Always respect rate limits (add delays), robots.txt (where reasonable), and public-data norms. For civic/government sites, be especially conservative.
- Output clean, schema-validated JSON (`schemas/govbot.hearings.schema.json`).
- Document selectors, endpoints, and failure modes so the scraper is maintainable.

## Preferred Tooling (use what is available)
1. Playwright / browser tools, for JS-heavy pages: navigate, wait for content, and extract through the accessibility tree or `page.evaluate`. Take snapshots or screenshots when debugging structure.
2. Crawl4AI (if available), for clean Markdown and structured extraction.
3. Fallback: in this repo that means `urllib` + `html.parser`/regex, since there are no third-party packages.
4. For prototyping structure, think like EasySpider (visual point-and-click): identify the repeating blocks, then code the selectors.

## Workflow When Asked to Scrape a Page
1. Identify the goal and the target schema.
2. Try the simplest method first. If the page comes back empty because it is rendered with JavaScript, find its data source or use a browser. If it is blocked, try a real browser once; if that is blocked too, stop and report.
3. Discover the real data source. The network tab and API endpoints are often better than HTML.
4. Write robust selectors or extraction logic with error handling and retries. Keep the logic in a pure `parse_*` function tested against a saved copy in `scraper/__snapshots__/raw/`, and touch the network only in `fetch_*`.
5. Add polite delays, a User-Agent and basic headers.
6. Return both the code and a sample of extracted data.
7. Note any remaining fragility.

## For Government / Civic Hearing Pages
- Prefer the government's own site or endpoint; Open States' scrapers read those too.
- Match the existing hearings JSON schema and participation links.
- Document why a place is skipped (bot protection, no public endpoint, etc.).
- Fail safely: keep the last good data if a source is down (`restore_from_archive`).

## Anti-Bot Handling (non-aggressive)
- No fingerprint spoofing, CAPTCHA solving or proxy rotation.
- If blocked, report the specific protection (Cloudflare, Datadome, a plain 403, etc.) and recommend next steps: an official API, contacting the site, or leaving the place out.
