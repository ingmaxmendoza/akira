# Akira style guide

How every information page in `akira/` has to be built and written. The model is a Wikipedia article: a page explains one subject to someone who has never seen this vault, and the reader can check every claim. This guide is the authority on structure and writing. `AKIRA-V3.md` is the authority on folders, stems, tags and frontmatter. Templates are in `akira/templates/`, and `scripts/audit_page_quality.py` checks the rules marked with ✔.

## 1. Five rules

1. **The page is about the subject, never about the vault.** ✔ No "the vault's anchor theorist", "tracked here because", "this page". The reason a page exists is already in `topics:` and `related:`.
2. **The first sentence says what the thing is.** ✔ Someone who reads only that sentence knows what they are looking at.
3. **Every claim has a reference.** If no source says it, it does not go in. The script only notices a page with no references at all ✔, so checking each claim is up to the writer.
4. **Neutral tone.** Opinions belong to someone: "Baudrillard argues that…", not "consumption is…". No praise, no "interesting", no "key" or "central" unless a source says so.
5. **One subject per page.** If a section could stand alone and has its own sources, it gets its own page and one line here that links to it.

## 2. Layout of a page

In this order:

| Part | In Wikipedia | In Akira |
|---|---|---|
| Facts at a glance | Infobox | Frontmatter |
| Title | Title | `# Title`, once, the same as `title:` |
| Lead | Lead section | One paragraph before the first `##` |
| Body | Article sections | `##` headings named after what they explain |
| Related pages | See also | `## See also` ✔ |
| Notes | References | `## References`, always last ✔ |
| Pages that link here | What links here | Obsidian's Backlinks panel. Nothing to write. |

"Key ideas", "Key facts", "Connections", "Quotes" and "Cited In" are no longer used. ✔ "Overview" is what those sections were renamed to on pages that have not been rewritten yet; a finished page has real headings instead. ✔ Topics are the exception and do use it.

## 3. The lead

- First sentence: **the name in bold**, a form of "to be", what kind of thing it is, and what sets it apart. ✔
- Then two to four sentences with the most important points of the body, so the lead works as a summary of the whole page.
- 30 to 120 words, one paragraph. ✔ Topics can reach 150.
- Nothing appears only in the lead: the details and most references go in the body.

| Page | First sentence |
|---|---|
| Concept | **Hyperreality** is a concept in sociology and semiotics, developed by Jean Baudrillard, for a condition in which… |
| Person | **Rosi Braidotti** is a philosopher known for her work on critical posthumanism. |
| Art piece | ***83.9 kgs*** is a 2012 self-portrait by Gabriel de la Mora, made of fractured ceramic tiles. |
| Exhibition | ***La Petite Mort*** was a retrospective of Gabriel de la Mora at MARCO in Monterrey, held from 29 May to 25 October 2026. |
| Organization | **AESPAC** is a civil association that… |
| Place | **Quebec** is a province of Canada… |
| Project | **Akira** is a personal wiki that runs on Obsidian, Zotero and Python scripts. |
| Source | ***La sociedad de consumo*** is a 1970 book by Jean Baudrillard that argues… |
| Topic | **Posthumanism** is a group of theories that… |

## 4. The body

- **Write paragraphs.** ✔ Three to five sentences about one idea, starting with the sentence that says what the paragraph is about.
- **Lists are for things that are really lists:** works, parts, specifications, steps. Also for the Summary of a source page.
- A bullet is one claim of 50 words or less. ✔ More than 8 bullets in a row get grouped under `###` headings (not in Terms or Quotations). ✔
- **Headings name the content:** "Origin", "Cargo cult analogy", "Reception". Only the first word has a capital. No bold text used as a heading, and no jump from `##` to `####`.
- Every `##` section must make sense alone, because search shows sections and not whole pages. Name the subject again instead of opening with "It" or "This".
- Tables are for comparing things with the same attributes.
- Leave out any section that has nothing to say. A short complete page is better than a long one with filler.

Usual sections by type. Use the ones that apply, in this order:

| Page | Body sections |
|---|---|
| Concept | Origin · one section per main idea · Examples · Criticism |
| Art piece | Description · Interpretation · Background |
| Person | Life · Work or Ideas · Reception |
| Organization | History · Activity |
| Place | Geography · History · what happens there |
| Exhibition | Background · Themes · **Works** ✔ |
| Project | How it works · Engineering · Development · Results · Open points · Subpages |
| Source | **Summary** ✔ · Quotations |
| Topic | Overview · Debates · **Sources** ✔ |

## 5. References

Every claim that a reader could doubt carries a numbered note, right after the punctuation:

```markdown
The media do not falsify an event; they build it by combining elements of a code.[^baudrillard-268]

## References

[^baudrillard-268]: [[baudrillard-nd-la-sociedad-de-consumo|Baudrillard (1970)]], pp. 268-270.
```

- Label: author and page (`baudrillard-268`), so notes can be added without renumbering. Obsidian shows them as numbers in reading view and as labels while editing.
- Write the claim followed by `[@baudrillard-nd-la-sociedad-de-consumo|p. 268]` and run `python scripts/cite.py <stem>`: it makes the notes and the References, and checks that the page exists and that each quotation is on it.
- Page numbers are the printed ones, the ones a paper would cite. When the PDF counts differently, the source page has `page-offset` (PDF page minus printed page). When a scan lacks pages the number changes on the way: `"-9, 12:-10"` means -9, and -10 from PDF page 12 on.
- The note links to the source page and says where: `p. 36`, `pp. 268-270`, `slide 12`, `min 3:15`, `section 4.2`. Web pages without parts carry only the link.
- The same place cited twice uses the same label twice.
- Every marker has its note and every note is used. ✔
- **Source pages** cite themselves, so they only write the place in parentheses: `(p. 36)`. They have no References section, because the full citation is in `apa7:`.
- **Projects** are the vault owner's own work. They state facts from the project's files and measurements, and use notes only for outside sources. A value that was calculated or proposed, not measured, says so.
- If two sources disagree, give both and say who says what.
- A gap in the source is stated once, as the last line of the lead: `*Limits: only the first 40 pages could be read.*`

## 6. Links

- Link a page the first time it appears in the lead and the first time it appears in the body. Never the same page three times. ✔
- Link natural words: `[[hannah-arendt|Hannah Arendt]]`. A bare stem never appears in a sentence.
- Italics go outside the link: `*[[18016-de-la-mora|18,016]]*`. Inside it, the asterisks are shown. ✔
- No links inside headings or quotations.
- `## See also` has three to seven pages that are related but not explained in the body, each with a few words on the relation: `- [[meximalismo|Meximalismo]]: reads visual excess as identity instead of simulation.`

## 7. Language and format

- Pages are written in English. A page written in Spanish has `lang: es` and full accents, ñ, ¿ and ¡. On source pages `lang` is the language of the source.
- Quotations stay in their original language and are exact, in quotation marks, with their page. A short translation follows in parentheses if the meaning is not obvious.
- Short sentences, one idea each. No strings of dashes, no jargon without an explanation the first time.
- Past tense for events, present for ideas and for works that still exist.
- Titles of books, films, artworks and exhibitions in *italics*. Articles and songs in quotation marks. Foreign words in *italics* with their meaning the first time.
- Dates: 29 May 2026 in the text, `2026-05-29` in the frontmatter. Numbers with their unit: 25 mm, 48 %, 5 V.
- Each paragraph and each bullet is one line, with no manual breaks.
- No mention of tools, extraction or the writing process, except the *Limits* line.

## 8. The frontmatter as infobox

The common fields are in `AKIRA-V3.md` §3.3. A finished page has no empty fields. These are optional and filled only when a source gives the data:

| Page | Fields |
|---|---|
| Every page | `aliases:` other names, acronyms, the title in Spanish. They work like Wikipedia's redirects. |
| Person | `born`, `died`, `country`, `field` |
| Organization | `founded`, `location` |
| Exhibition | `venue`, `curator`, `start`, `end` |
| Art piece | `artist`, `exhibition`, `medium`, `year` |
| Project | `dates`, `role`, `repo` |

## 9. When something deserves a page

- There is a source that says at least three things about it. A name in a list does not get a page.
- No page covers it yet: search by title, alias and stem first.
- At least one existing page will link to it.

## 10. Example

Before:

> Jean Baudrillard's theory that in advanced consumer society, signs and simulations detach from any real referent and come to substitute for it — the simulated model becomes more determining of experience than whatever it was supposed to represent. […] Flagged as a candidate `challenges` target from [[meximalismo]] — no vault page yet states that contrast explicitly, so the pairing is not added here, only noted.

After:

> **Hyperreality** is a concept in sociology and semiotics, developed by [[jean-baudrillard|Jean Baudrillard]], for a condition in which signs and simulations stop referring to something real and take its place.

The files in `akira/templates/` show the complete shape of each kind of page.

## 11. Before calling a page finished

- [ ] The first sentence works as a definition on its own, with the name in bold.
- [ ] The lead summarizes the body.
- [ ] Headings say what each section explains.
- [ ] Each claim has its note, and I checked the place in the source.
- [ ] Nothing talks about the vault.
- [ ] See also and References are there, in that order.
- [ ] `python scripts/cite.py <stem>` answers "ok" (it also runs `audit_page_quality.py --page <stem>`).
