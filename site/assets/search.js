/* Search every upcoming hearing and comment period (Govbot Public Hearings).

   Reads one file, hearings-data/search.json (built by search_index() in scraper/main.py), and
   only once someone uses a search box. Plain JS, no libraries. Two front ends share it:
     HearingSearch.dropdown(...)  the box on the main page: the best few results as you type
     HearingSearch.page(...)      search.html: every result, grouped by place, with filters
   Matching is forgiving: case and accents folded, any word order, word prefixes, one typo in a
   word of 5+ letters, bill numbers with or without spaces/dots (HB 1234 = hb1234 = H.B.1234),
   place names and codes, and a few synonyms (hearing/meeting, testimony/testify/comment).
   Outside text only ever reaches the page through textContent / text nodes. */
(function (root) {
  "use strict";

  /* ---------- folding and query parsing (pure; tested by scripts/test_search.js) ---------- */

  // Same rule as fold() in scraper/main.py: U.S. -> us, accents dropped, anything but a-z0-9 a space.
  const DOTS = /\b(?:[A-Za-z]\.){2,}/g;
  function fold(s) {
    return String(s || "").replace(DOTS, (m) => m.replace(/\./g, "") + " ").normalize("NFKD")
      .replace(/[̀-ͯ]/g, "").toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
  }

  const SYNONYMS = [["hearing", "hearings", "meeting", "meetings"],
    ["testimony", "testify", "testifying", "comment", "comments", "commenting"]];
  const SYN = new Map();
  SYNONYMS.forEach((g) => g.forEach((w) => SYN.set(w, g)));
  // Dropped when the query has other words (so "or" alone still finds Oregon).
  const STOP = new Set("a an the of and for to in on at by with from about my is are".split(" "));
  const MAX_TERMS = 8;

  const single = (w) => ({ text: w, alts: SYN.get(w) || [w] });
  // Query -> terms. A run of short letter words followed by a number is a bill number ("h b 1234" ->
  // hb1234), which also matches when its parts match separately (so "ward 5" still works).
  function parse(q) {
    let words = fold(q).split(" ").filter(Boolean);
    if (words.length > 1) { const kept = words.filter((w) => !STOP.has(w)); if (kept.length) words = kept; }
    const terms = [];
    for (let i = 0; i < words.length && terms.length < MAX_TERMS; i++) {
      let j = i, letters = "";
      while (j < words.length && /^[a-z]+$/.test(words[j]) && (letters + words[j]).length <= 5) letters += words[j++];
      if (j > i && j < words.length && /^\d+$/.test(words[j])) {
        terms.push({ text: letters + words[j], alts: [letters + words[j]], parts: words.slice(i, j + 1).map(single) });
        i = j;
      } else terms.push(single(words[i]));
    }
    return terms;
  }

  // At most one edit apart (insert, delete, substitute, or swap two neighbours).
  function edit1(a, b) {
    if (a === b) return true;
    const la = a.length, lb = b.length;
    if (Math.abs(la - lb) > 1) return false;
    let i = 0;
    while (i < la && i < lb && a[i] === b[i]) i++;
    if (la === lb) return a.slice(i + 1) === b.slice(i + 1) || (a[i] === b[i + 1] && a[i + 1] === b[i] && a.slice(i + 2) === b.slice(i + 2));
    return la > lb ? a.slice(i + 1) === b.slice(i) : a.slice(i) === b.slice(i + 1);
  }
  // A typo: the whole word, or the start of a longer word, one edit away (5+ letters, no digits:
  // a number one digit off is a different bill).
  const typoOk = (a) => a.length >= 5 && !/\d/.test(a);
  function near(a, w) {
    if (edit1(a, w)) return true;
    return w.length > a.length && (edit1(a, w.slice(0, a.length)) || edit1(a, w.slice(0, a.length + 1)));
  }
  // How well one query word matches one indexed word: 3 exact, 2 start of the word, 1 a typo.
  function wordScore(a, w) {
    if (w === a) return 3;
    if (a.length >= 3 && w.startsWith(a)) return 2;
    if (typoOk(a) && near(a, w)) return 1;
    return 0;
  }

  // Edit distance, giving up past max (for "Did you mean").
  function lev(a, b, max) {
    if (Math.abs(a.length - b.length) > max) return max + 1;
    let prev = Array.from({ length: b.length + 1 }, (_, j) => j);
    for (let i = 1; i <= a.length; i++) {
      const cur = [i];
      let low = i;
      for (let j = 1; j <= b.length; j++) {
        cur[j] = Math.min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1));
        if (cur[j] < low) low = cur[j];
      }
      if (low > max) return max + 1;
      prev = cur;
    }
    return prev[b.length];
  }

  /* ---------- the index ---------- */

  // Rows + an inverted index: word -> [row * 2 + (1 if the word is in the place/committee/bill
  // numbers, else 0)]. A place's own words (name, code) point at every one of its rows.
  function prepare(json) {
    const places = json.places || {}, rows = json.rows || [];
    const post = new Map(), byPlace = {};
    const add = (w, v) => { if (!w) return; const a = post.get(w); if (a) a.push(v); else post.set(w, [v]); };
    rows.forEach((r, i) => {
      (byPlace[r.p] = byPlace[r.p] || []).push(i);
      (r.h || "").split(" ").forEach((w) => add(w, i * 2 + 1));
      (r.t || "").split(" ").forEach((w) => add(w, i * 2));
    });
    Object.keys(places).forEach((c) => (places[c].h || "").split(" ")
      .forEach((w) => (byPlace[c] || []).forEach((i) => add(w, i * 2 + 1))));
    return { places, rows, post, words: [...post.keys()], cache: new Map(), generatedAt: json.generated_at };
  }

  // Rows matching one query word: row -> best score (doubled for a place/committee/bill-number word).
  function altRows(data, a) {
    let m = data.cache.get(a);
    if (m) return m;
    m = new Map();
    for (const w of data.words) {
      const s = wordScore(a, w);
      if (!s) continue;
      for (const v of data.post.get(w)) {
        const i = v >> 1, sc = s * (v & 1 ? 2 : 1);
        if ((m.get(i) || 0) < sc) m.set(i, sc);
      }
    }
    if (data.cache.size > 400) data.cache.clear();
    data.cache.set(a, m);
    return m;
  }
  function termRows(data, t) {
    const m = new Map();
    t.alts.forEach((a) => altRows(data, a).forEach((s, i) => { if ((m.get(i) || 0) < s) m.set(i, s); }));
    if (t.parts) {
      const maps = t.parts.map((p) => termRows(data, p));
      maps[0].forEach((s, i) => {
        let tot = s;
        for (let k = 1; k < maps.length; k++) { const v = maps[k].get(i); if (!v) return; tot = Math.min(tot, v); }
        if ((m.get(i) || 0) < tot) m.set(i, tot);
      });
    }
    return m;
  }

  /* ---------- dates ---------- */

  // "YYYY-MM-DDTHH:MM" now, in a place's time zone (the browser's own when it has none).
  const clock = {};
  function nowIn(tz, now) {
    try {
      const f = clock[tz || ""] || (clock[tz || ""] = new Intl.DateTimeFormat("en-CA", { timeZone: tz || undefined,
        year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23" }));
      const p = {};
      f.formatToParts(now).forEach((x) => { p[x.type] = x.value; });
      return p.year + "-" + p.month + "-" + p.day + "T" + p.hour + ":" + p.minute;
    } catch (e) { return now.toISOString().slice(0, 16); }
  }
  function addDays(day, n) {
    const d = new Date(Date.UTC(+day.slice(0, 4), +day.slice(5, 7) - 1, +day.slice(8, 10) + n));
    return d.toISOString().slice(0, 10);
  }
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
  // "2026-12-09T17:00:00" -> "Wed Dec 9, 5:00 PM" (the wall-clock time as published).
  function prettyDue(iso) {
    const m = /^(\d{4})-(\d\d)-(\d\d)(?:T(\d\d):(\d\d))?/.exec(iso || "");
    if (!m) return iso || "";
    const day = DAYS[new Date(Date.UTC(+m[1], m[2] - 1, +m[3])).getUTCDay()] + " " + MONTHS[m[2] - 1] + " " + Number(m[3]);
    if (!m[4]) return day;
    const h = Number(m[4]);
    return day + ", " + ((h + 11) % 12 + 1) + ":" + m[5] + " " + (h >= 12 ? "PM" : "AM");
  }

  /* ---------- search ---------- */

  const KINDS = ["state", "congress", "federal", "local"];
  // filters: { open, week, kinds: Set of KINDS }. Past hearings are always left out.
  // Returns { terms, total, groups: [{ code, name, kind, best, rows: [{ r, s, open, due }] }] }:
  // groups by best match then soonest; rows soonest first (canceled last).
  function search(data, q, filters, now) {
    const f = filters || {};
    now = now || new Date();
    const terms = parse(q);
    const kinds = f.kinds && f.kinds.size ? f.kinds : null;
    if (!terms.length && !f.open && !f.week && !kinds) return { terms, total: 0, groups: [] };
    let hits;
    if (terms.length) {
      const maps = terms.map((t) => termRows(data, t)).sort((a, b) => a.size - b.size);
      hits = new Map();
      maps[0].forEach((s, i) => {
        let tot = s;
        for (let k = 1; k < maps.length; k++) { const v = maps[k].get(i); if (!v) return; tot += v; }
        // A federal paperwork review ("Agency Information Collection Activities…") ranks below rules and hearings.
        hits.set(i, data.rows[i].n ? tot / 2 : tot);
      });
    } else hits = new Map(data.rows.map((r, i) => [i, 0]));
    const clocks = {};
    const groups = new Map();
    let total = 0;
    hits.forEach((s, i) => {
      const r = data.rows[i], P = data.places[r.p] || {}, tz = r.z || P.z || "";
      const nowStr = clocks[tz] || (clocks[tz] = nowIn(tz, now)), today = nowStr.slice(0, 10);
      const day = (r.d || "").slice(0, 10);
      if (day && day < today) return;
      const open = !r.x && !!r.o && (!r.k || r.k > nowStr);
      if (f.open && !open) return;
      if (f.week && !(day && day <= addDays(today, 6))) return;
      const kind = P.k || "state";
      if (kinds && !kinds.has(kind)) return;
      let g = groups.get(r.p);
      if (!g) groups.set(r.p, g = { code: r.p, name: P.n || r.p.toUpperCase(), kind, best: 0, soon: "~", rows: [] });
      const due = (open && r.k) || r.d || "~";
      g.rows.push({ r, s, open, due });
      if (s > g.best) g.best = s;
      if (!r.x && due < g.soon) g.soon = due;
      total++;
    });
    const list = [...groups.values()];
    list.forEach((g) => g.rows.sort((a, b) => (!!a.r.x - !!b.r.x) || a.due.localeCompare(b.due) || b.s - a.s));
    list.sort((a, b) => b.best - a.best || a.soon.localeCompare(b.soon) || a.name.localeCompare(b.name));
    return { terms, total, groups: list };
  }

  // The best few across every place (the main page's dropdown).
  function top(res, n) {
    const all = [];
    res.groups.forEach((g) => g.rows.forEach((x) => all.push(x)));
    return all.sort((a, b) => b.s - a.s || (!!a.r.x - !!b.r.x) || a.due.localeCompare(b.due)).slice(0, n);
  }

  // "Did you mean": each word that finds nothing on its own swapped for the closest indexed word
  // (two edits at most; the commoner word wins a tie), offered only if the new query finds something.
  function suggest(data, q, filters, now) {
    const terms = parse(q);
    let changed = false;
    const out = terms.map((t) => {
      if (termRows(data, t).size || t.text.length < 4 || /\d/.test(t.text)) return t.text;
      let best = null, bd = 3, bf = 0;
      for (const w of data.words) {
        if (w.length < 3 || /\d/.test(w) || Math.abs(w.length - t.text.length) > 2) continue;
        const d = lev(t.text, w, 2), n = data.post.get(w).length;
        if (d < bd || (d === bd && n > bf)) { bd = d; best = w; bf = n; }
      }
      if (best && bd <= 2) { changed = true; return best; }
      return t.text;
    });
    if (!changed) return null;
    const s = out.join(" ");
    return search(data, s, filters, now).total ? s : null;
  }

  // Does a word on the page match the query? (for <mark>). Cached per query.
  function matcher(terms) {
    const alts = [];
    const take = (t) => { t.alts.forEach((a) => alts.push(a)); (t.parts || []).forEach(take); };
    terms.forEach(take);
    const seen = new Map();
    return (word) => {
      const w = fold(word).replace(/ /g, "");
      if (!w) return false;
      if (!seen.has(w)) seen.set(w, alts.some((a) => wordScore(a, w) > 0));
      return seen.get(w);
    };
  }

  /* ---------- the page side ---------- */

  const hasDom = typeof document !== "undefined";
  const reduced = () => hasDom && matchMedia("(prefers-reduced-motion: reduce)").matches;
  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }
  const fmt = (n) => n.toLocaleString("en-US");
  // Text with the matching words in <mark>, built from text nodes (never innerHTML).
  function marked(text, hit) {
    const frag = document.createDocumentFragment();
    let last = 0;
    String(text).replace(/[A-Za-zÀ-ɏ0-9]+(?:\.[A-Za-z0-9]+)*/g, (m, off) => {
      if (hit(m)) {
        if (off > last) frag.append(text.slice(last, off));
        frag.append(el("mark", null, m));
        last = off + m.length;
      }
      return m;
    });
    if (last < text.length) frag.append(text.slice(last));
    return frag;
  }

  let dataP = null;
  // search.json first; then search-federal.json (every open federal comment period, ~100 KB
  // compressed), merged in when it lands: `onFull` gets the fuller index then. Without it,
  // federal results are the few the page lists.
  let fullP = null;
  function load(base, onFull) {
    if (!dataP) {
      const raw = fetch((base || "") + "hearings-data/search.json")
        .then((r) => { if (!r.ok) throw new Error(r.status); return r.json(); });
      dataP = raw.then(prepare).catch((e) => { dataP = fullP = null; throw e; });
      fullP = raw.then((main) => fetch((base || "") + "hearings-data/search-federal.json")
        .then((r) => (r.ok ? r.json() : null))
        .then((fed) => (fed && fed.rows && fed.rows.length
          ? prepare(Object.assign({}, main, { rows: main.rows.filter((r) => r.p !== "us").concat(fed.rows) }))
          : null)))
        .catch(() => null);
    }
    if (onFull) fullP.then((d) => { if (d) onFull(d); });
    return dataP;
  }

  // Recent searches, on this device only (max 5).
  const RECENT_KEY = "ph-recent-searches";
  function recent() {
    try { const v = JSON.parse(localStorage.getItem(RECENT_KEY) || "[]"); return Array.isArray(v) ? v.filter((x) => typeof x === "string").slice(0, 5) : []; }
    catch (e) { return []; }
  }
  function remember(q) {
    q = String(q || "").trim();
    if (!q) return;
    const list = [q].concat(recent().filter((x) => x.toLowerCase() !== q.toLowerCase())).slice(0, 5);
    try { localStorage.setItem(RECENT_KEY, JSON.stringify(list)); } catch (e) { /* storage blocked: fine */ }
  }
  function forget() { try { localStorage.removeItem(RECENT_KEY); } catch (e) { /* fine */ } }

  // Where a result opens: its place on the main page, with the hearing found and flashed there;
  // a federal comment period the page doesn't list (`f`) opens its own Federal Register page.
  const hearingHref = (home, r) => (r.f ? r.u : home + "#hg-" + r.p + "/" + encodeURIComponent(r.i));

  // One result card. Its main link opens the hearing in its place's panel; its own official
  // page (when it has one) is a separate link beside it.
  function card(x, data, hit, home, onOpen) {
    const r = x.r, P = data.places[r.p] || {};
    const li = el("li", "hs-item" + (r.x ? " is-canceled" : ""));
    const a = el("a", "hs-card");
    a.href = hearingHref(home, r);
    if (r.f) {
      a.target = "_blank"; a.rel = "noopener";
      a.setAttribute("aria-label", (r.c || P.n || "") + ": " + (r.s || "") + " (Federal Register, opens in a new tab)");
    }
    const top = el("span", "hs-top");
    top.append(el("span", "hs-when", r.w || prettyDue(r.d)));
    if (r.x) top.append(el("span", "hs-pill is-canceled", "Canceled"));
    else if (x.open && r.k) top.append(el("span", "hs-pill is-due", "Comment due " + prettyDue(r.k)));
    else if (x.open) top.append(el("span", "hs-pill is-open", r.p === "us" ? "Open for comment" : "Comment open"));
    a.append(top);
    const head = el("span", "hs-head");
    head.append(marked(P.n || r.p.toUpperCase(), hit));
    if (r.c) { head.append(" · "); head.append(marked(r.c, hit)); }
    a.append(head);
    const sub = r.s || r.l;
    if (sub) { const s = el("span", "hs-sub"); s.append(marked(sub, hit)); a.append(s); }
    if (r.s && r.l) { const l = el("span", "hs-loc"); l.append(marked(r.l, hit)); a.append(l); }
    // Bills: the matching ones first, three at most.
    const bills = (r.b || []).filter((b) => r.p !== "us");
    if (bills.length) {
      const isHit = (b) => hit(b[0]) || fold(b[0]).split(" ").some(hit) || (b[1] && fold(b[1]).split(" ").some(hit));
      const shown = bills.filter(isHit).concat(bills.filter((b) => !isHit(b))).slice(0, 3);
      const line = el("span", "hs-bills");
      shown.forEach((b, k) => {
        if (k) line.append(" · ");
        const id = el("b", null);
        if (hit(b[0])) id.append(el("mark", null, b[0]));     // the whole number ("hb1234" typed as one word)
        else id.append(marked(b[0], hit));
        line.append(id);
        if (b[1]) { line.append(" "); line.append(marked(b[1], hit)); }
      });
      if (bills.length > 3) line.append(" · +" + fmt(bills.length - 3) + " more");
      a.append(line);
    }
    a.addEventListener("click", () => onOpen && onOpen(r));
    li.append(a);
    if (r.u && !r.f) {
      li.classList.add("has-own");
      const own = el("a", "hs-own", r.p === "us" ? "Read the rule ↗" : "Official page ↗");
      own.href = r.u; own.target = "_blank"; own.rel = "noopener";
      own.setAttribute("aria-label", (r.p === "us" ? "Read the rule: " : "Official page: ") + (r.c || P.n || "") + " (opens in a new tab)");
      li.append(own);
    }
    return li;
  }

  // ↑/↓ through the result links (the box counts as the first stop), Esc back to the box.
  // flush() first draws any results still waiting on the debounce, so they don't redraw under the focus.
  function arrowNav(input, container, onEsc, flush) {
    const stops = () => [input].concat([...container.querySelectorAll(".hs-card, .hs-nav")].filter((n) => n.offsetParent !== null));
    const move = (e) => {
      if (e.key !== "ArrowDown" && e.key !== "ArrowUp" && e.key !== "Escape") return;
      if (e.key === "Escape") { if (e.target !== input) { e.preventDefault(); input.focus(); } else onEsc(e); return; }
      if (e.target === input && e.key === "ArrowDown") flush();
      const list = stops(), i = list.indexOf(document.activeElement);
      if (i < 0 || list.length < 2) return;
      const j = e.key === "ArrowDown" ? Math.min(i + 1, list.length - 1) : Math.max(i - 1, 0);
      if (j === i) return;
      e.preventDefault();
      list[j].focus();
    };
    input.addEventListener("keydown", move);
    container.addEventListener("keydown", move);
  }

  // "/" anywhere but a text field focuses the box.
  function slashFocus(input) {
    document.addEventListener("keydown", (e) => {
      if (e.key !== "/" || e.ctrlKey || e.metaKey || e.altKey) return;
      const t = e.target;
      if (t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName))) return;
      e.preventDefault();
      input.focus();
    });
  }

  const DEBOUNCE = 130;
  const EXAMPLES = ["housing", "education", "water", "budget", "health", "transportation", "taxes", "Congress", "Chicago", "energy"];
  // Example searches that find something today (so a button never leads nowhere).
  function examples(data, n) { return EXAMPLES.filter((q) => search(data, q).total).slice(0, n || 5); }

  function chipButton(label, onClick, cls) {
    const b = el("button", "hs-chip" + (cls ? " " + cls : ""), label);
    b.type = "button";
    b.addEventListener("click", onClick);
    return b;
  }
  function countText(res) {
    const places = res.groups.length;
    return res.total ? fmt(res.total) + " result" + (res.total === 1 ? "" : "s") + " in " + fmt(places) + " place" + (places === 1 ? "" : "s") : "No results";
  }
  // The suggestions shown when nothing matches: "Did you mean …", then example searches.
  function noResults(box, data, q, filters, run) {
    const filtered = filters && (filters.open || filters.week || (filters.kinds && filters.kinds.size));
    box.append(el("p", "hs-none", (q ? "Nothing coming up matches \u201c" + q + "\u201d" : "Nothing coming up") +
      (filtered ? " with these filters." : ".")));
    const dym = q && suggest(data, q, filters);
    if (dym) {
      const p = el("p", "hs-dym", "Did you mean ");
      p.append(chipButton(dym, () => run(dym), "hs-nav"));
      p.append("?");
      box.append(p);
    }
    const ex = examples(data);
    if (ex.length) {
      const p = el("div", "hs-try");
      p.append(el("span", "hs-try-lbl", "Try"));
      ex.forEach((x) => p.append(chipButton(x, () => run(x), "hs-nav")));
      box.append(p);
    }
  }
  function recentBlock(run, after) {
    const list = recent();
    if (!list.length) return null;
    const wrap = el("div", "hs-recent");
    wrap.append(el("span", "hs-try-lbl", "Recent"));
    list.forEach((x) => wrap.append(chipButton(x, () => run(x), "hs-nav")));
    wrap.append(chipButton("Clear", () => { forget(); after(); }, "hs-nav hs-clear"));
    return wrap;
  }

  /* The main page's box: the best few results under it as you type; Enter opens search.html. */
  function dropdown(opts) {
    const input = opts.input, drop = opts.drop, live = opts.live, form = input.form;
    let data = null, timer = 0, skel = 0, last = "";
    const close = () => { drop.hidden = true; drop.replaceChildren(); };
    const run = (q) => { input.value = q; input.focus(); render(); };
    function render() {
      clearTimeout(skel);
      const q = input.value.trim();
      if (!q) {
        const rb = recentBlock(run, render);
        if (rb) { drop.replaceChildren(rb); drop.hidden = false; } else close();
        live.textContent = "";
        return;
      }
      if (!data) {   // still loading: a quiet placeholder, only if it takes a moment
        skel = setTimeout(() => { drop.replaceChildren(el("p", "hs-wait", "Loading every hearing…")); drop.hidden = false; }, 300);
        return;
      }
      if (q === last && !drop.hidden) return;
      last = q;
      const res = search(data, q);
      const hit = matcher(res.terms);
      drop.replaceChildren();
      drop.hidden = false;
      if (!res.total) noResults(drop, data, q, null, run);
      else {
        drop.append(el("p", "hs-count", countText(res)));
        const ul = el("ul", "hs-list");
        top(res, opts.max || 6).forEach((x) => ul.append(card(x, data, hit, "", (r) => { remember(q); close(); })));
        drop.append(ul);
        const all = el("a", "hs-all hs-nav", "See all " + fmt(res.total) + " result" + (res.total === 1 ? "" : "s") + ", grouped by place →");
        all.href = "search.html?q=" + encodeURIComponent(q);
        all.addEventListener("click", () => remember(q));
        drop.append(all);
      }
      live.textContent = countText(res);
    }
    input.addEventListener("input", () => { clearTimeout(timer); last = ""; timer = setTimeout(() => { timer = 0; render(); }, DEBOUNCE); });
    input.addEventListener("focus", render);
    form.addEventListener("submit", (e) => { if (!input.value.trim()) e.preventDefault(); else remember(input.value.trim()); });
    arrowNav(input, drop, () => { if (input.value) { input.value = ""; render(); } else close(); },
      () => { if (timer) { clearTimeout(timer); timer = 0; render(); } });
    // Leave the box and its results: they fold away.
    form.addEventListener("focusout", (e) => { if (!form.contains(e.relatedTarget)) setTimeout(() => { if (!form.contains(document.activeElement)) close(); }, 0); });
    document.addEventListener("pointerdown", (e) => { if (!form.contains(e.target)) close(); });
    const got = (d) => { data = d; if (document.activeElement === input) render(); };
    return load("", got).then(got)
      .catch(() => { if (input.value.trim()) { drop.replaceChildren(el("p", "hs-wait", "Search didn’t load right now. Please try again shortly.")); drop.hidden = false; } });
  }

  /* search.html: every result, grouped by place, with quick filters; the address keeps ?q=. */
  const PER_GROUP = 5, GROUP_MAX = 200;
  const KIND_LABEL = { state: "States", congress: "Congress", federal: "Federal", local: "Local" };
  function page(opts) {
    const input = opts.input, out = opts.results, status = opts.status, jump = opts.jump, chips = opts.filters;
    const baseTitle = document.title;
    const params = new URLSearchParams(location.search);
    const fl = (params.get("f") || "").split(",");
    const filters = { open: fl.includes("open"), week: fl.includes("week"), kinds: new Set(fl.filter((k) => KINDS.includes(k))) };
    input.value = params.get("q") || "";
    let data = null, failed = false, timer = 0, skel = 0;
    const expanded = new Set();

    // Filter chips: toggles, kept in the address (?f=open,week,state).
    const filterDefs = [["open", "Open for comment"], ["week", "This week"]].concat(KINDS.map((k) => [k, KIND_LABEL[k]]));
    const isOn = (k) => (k === "open" || k === "week" ? filters[k] : filters.kinds.has(k));
    filterDefs.forEach(([k, label], n) => {
      const b = el("button", "hs-chip hs-filter", label);
      b.type = "button";
      b.setAttribute("aria-pressed", String(isOn(k)));
      if (n === 2) chips.append(el("span", "hs-sep"));
      b.addEventListener("click", () => {
        if (k === "open" || k === "week") filters[k] = !filters[k];
        else if (filters.kinds.has(k)) filters.kinds.delete(k); else filters.kinds.add(k);
        b.setAttribute("aria-pressed", String(isOn(k)));
        expanded.clear();
        render(true);
      });
      chips.append(b);
    });

    function syncUrl() {
      const q = input.value.trim();
      const f = [filters.open && "open", filters.week && "week"].concat([...filters.kinds]).filter(Boolean);
      const p = new URLSearchParams();
      if (q) p.set("q", q);
      if (f.length) p.set("f", f.join(","));
      const s = p.toString();
      history.replaceState(null, "", location.pathname + (s ? "?" + s : ""));
    }
    const run = (q) => { input.value = q; remember(q); input.focus(); render(true); };

    function render(user) {
      clearTimeout(skel);
      if (user) syncUrl();
      const q = input.value.trim();
      const anyFilter = filters.open || filters.week || filters.kinds.size;
      if (failed) { out.replaceChildren(el("p", "hs-none", "Search didn’t load right now. Please try again shortly.")); return; }
      if (!data) {
        if (q || anyFilter) skel = setTimeout(() => {
          out.replaceChildren(...[0, 1, 2].map(() => el("div", "hs-skel")));
          out.setAttribute("aria-busy", "true");
        }, 300);
        return;
      }
      out.removeAttribute("aria-busy");
      jump.replaceChildren();
      jump.hidden = true;
      if (!q && !anyFilter) {
        document.title = baseTitle;
        status.textContent = "";
        const intro = el("div", "hs-start");
        const rb = recentBlock(run, () => render(false));
        if (rb) intro.append(rb);
        const ex = examples(data, 6);
        if (ex.length) {
          const p = el("div", "hs-try");
          p.append(el("span", "hs-try-lbl", "Try"));
          ex.forEach((x) => p.append(chipButton(x, () => run(x), "hs-nav")));
          intro.append(p);
        }
        out.replaceChildren(intro);
        return;
      }
      const res = search(data, q, filters);
      const hit = matcher(res.terms);
      const count = countText(res);
      status.textContent = count;
      document.title = (q ? "“" + q + "” · " : "") + (res.total ? fmt(res.total) + " result" + (res.total === 1 ? "" : "s") : "No results") + " · " + baseTitle;
      if (!res.total) { out.replaceChildren(); noResults(out, data, q, filters, run); return; }
      // Jump chips: one per place, with its count.
      if (res.groups.length > 1) {
        jump.append(el("span", "hs-try-lbl", "Jump to"));
        res.groups.forEach((g) => {
          const b = chipButton("", () => {
            const h = document.getElementById("hs-g-" + g.code);
            h.scrollIntoView({ behavior: reduced() ? "auto" : "smooth", block: "start" });
            h.focus({ preventScroll: true });
          }, "hs-jumpchip");
          b.append(el("span", null, g.name), el("span", "hs-n", fmt(g.rows.length)));
          jump.append(b);
        });
        jump.hidden = false;
      }
      const frag = document.createDocumentFragment();
      res.groups.forEach((g) => {
        const sec = el("section", "hs-group");
        const h = el("h2", "hs-group-h");
        h.id = "hs-g-" + g.code;
        h.tabIndex = -1;
        h.append(el("span", null, g.name), el("span", "hs-n", fmt(g.rows.length)));
        sec.append(h);
        const ul = el("ul", "hs-list");
        const open = expanded.has(g.code);
        g.rows.slice(0, open ? GROUP_MAX : PER_GROUP).forEach((x) => ul.append(card(x, data, hit, "./", () => remember(q))));
        sec.append(ul);
        if (!open && g.rows.length > PER_GROUP) {
          const more = chipButton("Show all " + fmt(g.rows.length) + " in " + g.name, () => {
            expanded.add(g.code);
            const keep = more.getBoundingClientRect().top;
            render(false);
            // Keep the reader where they were, and put focus on the first newly shown result.
            const sec2 = document.getElementById("hs-g-" + g.code);
            const cards = sec2 ? sec2.parentNode.querySelectorAll(".hs-card") : [];
            if (cards[PER_GROUP]) { cards[PER_GROUP].focus({ preventScroll: true }); window.scrollBy(0, cards[PER_GROUP].getBoundingClientRect().top - keep); }
          }, "hs-more hs-nav");
          sec.append(more);
        } else if (open && g.rows.length > GROUP_MAX) sec.append(el("p", "hs-note", "Showing the first " + fmt(GROUP_MAX) + ". Add a word to narrow it down."));
        if (g.code === "us") sec.append(el("p", "hs-note", "Federal: only the comment periods closing soonest are listed here; each place’s panel links the Federal Register’s full list."));
        frag.append(sec);
      });
      out.replaceChildren(frag);
    }

    input.addEventListener("input", () => { clearTimeout(timer); expanded.clear(); timer = setTimeout(() => { timer = 0; render(true); }, DEBOUNCE); });
    input.form.addEventListener("submit", (e) => { e.preventDefault(); clearTimeout(timer); remember(input.value.trim()); render(true); });
    arrowNav(input, out, () => { if (input.value) { input.value = ""; expanded.clear(); render(true); } },
      () => { if (timer) { clearTimeout(timer); timer = 0; render(true); } });
    slashFocus(input);
    if (input.value.trim()) remember(input.value.trim());
    render(false);
    const got = (d) => { data = d; render(false); };
    return load(opts.base || "", got).then(got)
      .catch(() => { failed = true; render(false); });
  }

  const api = { fold, parse, edit1, lev, prepare, search, top, suggest, matcher, nowIn, addDays, prettyDue,
    load, dropdown, page, slashFocus, recent, remember, forget, hearingHref };
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.HearingSearch = api;
})(typeof window !== "undefined" ? window : globalThis);
