# Accessibility

Govbot Public Hearings exists so that anyone can find a public hearing and take part in it. That includes people who use a screen reader, a keyboard, zoom, voice control or reduced motion, and people on an old phone or a slow connection.

## Our goal

We aim to meet [WCAG 2.2](https://www.w3.org/TR/WCAG22/) Level AA. That is a target, not a claim: no formal accessibility audit has been done, so we don't say the site conforms.

## What the site does today

- **Every place without the map:** each state, city and board can be picked from a labelled list as well as from the map. Each map state is also a button you can reach with the keyboard.
- **Plain pages for every place:** each one has its own page (for example [Illinois](https://govbot-public-hearings.vercel.app/places/illinois.html)) with its steps and upcoming hearings as plain text, readable without JavaScript.
- **Your calendar or spreadsheet:** hearings come as calendar files and spreadsheets, so you can use them in tools you already know.
- **Motion:** animations stop when they're off screen. When your device asks for reduced motion, they show one still picture instead.
- **Themes:** there are light and dark themes; text is meant to read at full contrast in both, and the sketched textures never sit behind small type.
- **No barriers to entry:** there are no accounts, no tracking and no pop-ups. Follow any place by RSS without signing up.

## Supported environments

| What | How we check it |
|---|---|
| Chrome and Edge (Chromium), on phone and desktop screen sizes | Automated browser checks on changes, in both themes |
| Reduced motion | Checked when an animation changes |
| Firefox and Safari | Expected to work; not tested on every change |
| Screen readers (VoiceOver, NVDA, TalkBack, JAWS) | **Not yet tested regularly.** Reports from screen-reader users are especially welcome. |

## Known limitations

- **The fireworks at the top of the page keep playing while they're on screen, with no pause button** (they stop when you scroll past them). Turning on your device's reduced-motion setting stops them. A pause button is planned.
- **There is no "Skip to content" link yet.** The page header is shared with Govbot's site, and the link will be added there.
- **The map is visual.** Use the "Pick from the list" menu or a place's own page instead.
- **Government documents aren't ours.** Agendas, notices and comment forms belong to each legislature, council or agency, and many are scanned PDFs that a screen reader can't read. Where we can, the hearing's subject and bills are written on our page with a link to the source.

## Report a barrier

If something on the site gets in your way, please tell us. You don't need to tell us anything about yourself or your disability, and you don't need to send a screenshot.

- **Email:** [chn.govbot@gmail.com](mailto:chn.govbot@gmail.com)
- **GitHub:** open an issue with the [Accessibility barrier](https://github.com/frankies2727/govbot-public-hearings/issues/new?template=accessibility.md) template.

It helps to say which page you were on and what you were trying to do.

## How we respond

- We aim to reply within a week.
- Each report becomes an issue labelled `accessibility`, so the work can be followed in public. Anything identifying you stays out of it.
- Barriers that stop someone finding a hearing or reaching the official way to take part come first.
- We tell you when it's fixed, or why it can't be fixed yet and what to do meanwhile.

## For contributors, people and coding agents alike

Before calling a change done, check that it:

- works with the keyboard alone, with a visible focus outline;
- gives every control and image a name a screen reader can read;
- keeps text at 4.5:1 contrast or better in both themes, and never shows information by colour alone;
- respects reduced motion, and gives anything that moves for more than five seconds a way to pause it;
- works at phone width without sideways scrolling.

These are part of question 3, "What regressions could it introduce?", in [CLAUDE.md](CLAUDE.md).

## Who keeps this current

The Govbot Public Hearings maintainers. We review this statement when we add a kind of place or change the page's design, and at least once a year.

Last reviewed: November 29, 2026.

Suggestions for this statement are welcome at the same email address.
