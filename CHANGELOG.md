# Changelog — Lettering Bench

**Lettering Bench** (`ThePerramus/lettering-bench`, branch `v2.8.8-work`) is a fork of
[Comic Translate](https://github.com/ogkalu2/comic-translate), based on upstream `v2.8.9`. It adds
a workflow for pages that already have a translation to reuse instead of retranslating them, plus
several general-purpose editing and lettering improvements built along the way.

83 commits, 69 files touched, roughly +7,010/−430 lines relative to `v2.8.9`.

## Reference-page reveal workflow

For comics where a high-quality foreign-language scan and a separate, already-translated
low-quality scan both exist, re-running OCR and translation on the HQ page throws away a
translation that's already correct. This workflow cleans the HQ page's bubbles as usual, aligns
the LQ scan onto it, and reveals the LQ page's own pixels through the holes.

- **Manual corner alignment** — drag a semi-transparent overlay of the reference scan by its four
  corners until its art lines up with the page.
- **Automatic starting guess** — detects text blocks and panel boundaries on both scans and fits a
  starting perspective transform from the matches.
- **Reset Alignment** — one click back to the default full-page rectangle if the automatic guess
  goes wrong.
- **Bulk reference books** — load a whole cbz/cbr of the reference edition and pair pages to the
  working book by index plus an offset.
- **Piecewise offsets** — set a new offset partway through a book so inserted/divider pages don't
  throw off every page after them.
- **Per-page exclusion** — mark an HQ-only bonus page as having no reference counterpart at all.
- **Reveal Pencil** — an inpainting-style brush that paints with the aligned reference's own pixels
  instead of a flat color.
- **Content-aware auto-reveal** — reveals only the reference's actual detected text (dilated to
  keep its anti-aliased/halftone edges), not the whole cleaned rectangle, so an irregular bubble's
  corners keep Clean's own fill instead of the reference's off-tone scan background.
- **Pipeline integration** — on a reference page, Recognize/Translate disable themselves and
  Render reveals instead of drawing new text.
- **Re-letter mode** — a per-page "Translated Text" choice in the Reference Page panel: *Reveal
  Original* (the above) or *Re-letter*, which reads the reference's translated text and letters it
  as normal, editable text in the chosen font instead of bringing over the reference's pixels.
  - **Recognize** reads the aligned reference, not the working page, and puts the result straight
    into each box's translation. With a vision LLM as the translator it reads the whole page in
    one request (boxes given by position, including text a box cuts off); otherwise the OCR engine
    reads each box, in the target language.
  - **Translate** becomes a proofreading pass: the LLM gets the reference page plus each box's
    current text and returns what is actually printed, without translating or rewording.
  - Line breaks and end-of-line hyphenation from the reference's lettering are removed, so Render
    re-wraps and re-hyphenates the text to the box. Detect and the Text panel stay available.
  - The mode picked becomes the default for pages not worked on yet; pages already cleaned keep
    theirs.
- **Full persistence** — alignment, offsets, exclusions, re-letter modes, and the reference book's
  path all survive closing and reopening the project.

## Workspace

- **Redesigned top toolbar** — collapsible page list, floating page-navigation arrows, and a
  compact Automatic mode row (with the loading spinner in it).
- **Icon rail instead of the right panel** — the tool rows became a narrow icon rail with two
  on-demand flyout panels (Text and Reference Page); the left nav rail is grouped, and a panel
  closed by hand stays closed across page switches. The paint-tool size box sits under the
  flyouts, top right.
- **More room for the page** — the 10px gutter around the canvas is gone.
- **Scroll past a fully visible page** — the mouse wheel can move the page out from under the
  floating panels even when it fits on screen (useful on a vertical monitor), in smooth steps
  instead of big jumps. Ctrl+wheel still zooms.

## Precision editing

- **Original page overlay** — Space (or the eye button in the tool rail's Text group) toggles the
  original scan over the page at 50% opacity, to check where the lettering sits against the
  original. Nothing underneath is hidden or changed, and boxes can still be selected, moved,
  resized and rotated through it. Space keeps typing spaces while a box is being edited; the
  overlay goes away on a page switch.

- **Shift-constrain** — hold Shift while drawing with the brush, eraser, pencil, patch eraser, or
  reveal pencil to lock the stroke to a straight horizontal or vertical line.
- **Arrow-key nudging** — 1px steps (10px with Shift) for reference-alignment corners and selected
  text boxes, coalesced into a single undo step.

## Lettering & text rendering

- **Oval (balloon-shaped) lines** — the Text panel's *Oval* option fits a box's lines to an oval,
  short at the top and bottom and long in the middle as a letterer would, instead of a rectangle
  of equal lines. The oval is as wide as the box and just tall enough for the text, follows the
  box when it's resized, and falls back to the rectangle when the text can't fit an oval. Editing,
  per-word formatting, outline, undo, saving and export all keep working with it. (A crash that
  could happen when drawing oval boxes, depending on memory cleanup timing, is fixed.)
- **Multi-page Render matches single-page Render** — rendering several selected pages at once now
  also applies the emphasis bold, the oval / balloon shape by box type and the centering in the
  balloon, using each page's image with its cleaned patches (one page in memory at a time).
- **Rectangular boxes take their balloon's width** — a caption or sign inside a detected balloon
  or caption box is as wide as it (inner margin included) instead of the original text's width,
  so a longer translation no longer ends up as a narrow column spilling out of it.
- **Rotated boxes keep fitting their balloon** — when a *Balloon Shape* box is rotated by hand,
  releasing the mouse re-fits its lines to the balloon (or letter, newspaper cutting...) as seen
  at the new angle, keeping the box's center where it was left: a rotated rectangle of paper
  gets even lines again instead of a skewed diagonal shape. Rotation and re-fit undo as one step.
  Rendering or re-translating an already rotated box fits it the same way.
- **Lines follow the balloon's real shape** — on Render, a balloon-shaped box takes the balloon's
  actual outline (found with the same interior detection Clean uses, tail - bottom or side -
  left out, 7% inner margin): every line gets the free width at its height and the text is
  centered in the balloon's body. The shape is stored with the box in proportions, so it follows
  resizing, and survives saving, reloading, export and undo; when no shape can be found it's the
  oval as before. The Text panel option is now *Balloon Shape*. Words under five letters are no
  longer hyphenated (trailing punctuation used to count, splitting "fi-ni.").
- **Boxes fitted and centered in their balloon** — Render letters Dialogue, Shout and Whisper
  boxes in an oval and Captions, Signs, Sound Effects and untyped boxes in a rectangle (each
  type's style can change that), and centers every box in its detected balloon (or in the
  original text's box when there's none). The font size is never changed - the min/max size
  settings rule as before: for an oval, the box width is picked so the oval has about the
  balloon's proportions without being wider than it (8% inner margin). Text that doesn't fit
  stays centered and overflows evenly. Re-translating a box refits and recenters it. Oval lines
  break only between words or at syllable hyphens.
- **Emphasis carried over** — the AI translator marks the words of its translation that carry
  visibly emphasized lettering in the original (bold/heavier than the rest of the balloon), and
  Render puts them in bold; the re-letter read/correct does the same for words printed in bold.
  The markers never reach the translation text: the words are kept apart and matched as whole
  words, so they survive edits to the translation. 
- **Article / Prose Page type** — a box type for the text of pages that aren't comic panels
  (introductions, forewords, notes, editorial articles, their titles), so they get their own
  style instead of being lettered as captions. The AI classifies it like the other types; it's
  lettered in a rectangle.
- **Text styles by box type** — the AI translator (GPT, Claude, Gemini, Custom) also classifies
  each box, in the same request, as Dialogue, Caption, Shout, Whisper / Thought, Sound Effect or
  Sign; the re-letter read/correct does too. The Text panel's new *Type* row shows and changes a
  box's type (a type picked by hand isn't overwritten by later classifications). *Save Style*
  stores the selected box's formatting (font, bold/italic/underline, alignment, color, outline,
  line spacing) as its type's style and restyles that type's boxes on the page; Render then
  letters every box with its type's style, fitting the size with that font. Types without a
  style use the panel's settings. Styles are saved with the project, and the last ones saved
  are the starting point for new projects.
- **Formatting individual words** — select words inside a box being edited (double-click to edit)
  and Bold/Italic/Underline (or Ctrl+B/I/U), font, size and color apply to just those words. The
  buttons now follow the selection: they used to keep whatever was applied last, so a click meant
  to bolden a word un-bolded it. The selection survives formatting, so several formats can be
  stacked, and changing the whole box's font no longer wipes per-word bold/italic.
- **Format several boxes at once** — alignment, bold/italic/underline, outline and line spacing
  apply to every selected text box, not just the current one.
- **Justify alignment** — a fourth option beside left/center/right; the paragraph's final line
  keeps its natural width instead of being stretched.
- **Live word-wrap** — neither the manual Render step nor the automatic "Translate All"
  pipeline bake hard line breaks into the translation anymore; the text box reflows live
  when the font size or box size changes.
- **Syllable hyphenation** — long words that don't fit a narrow bubble break at a real syllable
  boundary instead of overflowing or splitting arbitrarily.

## Assisted page review

- **Review Page** (new panel, alert icon in the tool rail's Text group) — the AI translator looks
  over the finished page as it will be exported, together with each box's position, source text
  and translation, and lists only concrete problems: text crossing or touching its balloon's
  outline or cut off, leftover original lettering, untranslated text (signs, captions, sound
  effects), clear mistranslations or omissions, and typos - at most 15, one short sentence each,
  in the target language; style preferences and anything it isn't sure about are left out.
  Nothing is changed: clicking a finding selects its text box, or outlines the spot in red and
  scrolls there. The page is sent with a labelled grid in its margin so the model names the
  grid cell; its coordinates, in whatever convention it uses (pixels, 0-1000, x/y or y/x), are
  read the way that agrees with that cell. Findings are kept per page while the app is open.
  Needs an LLM translator with image input.

## Recognition

- **Custom OCR engine** — any OpenAI-compatible vision endpoint (URL, model, API key), mirroring
  the existing Custom translator; works with e.g. Gemini's OpenAI-compatible API.
- **Progress bar with Cancel for long steps** — OCR, Translate and the re-letter read/correct
  show a progress bar in place of the spinner: the step, page and box being processed, elapsed
  time, and a second line while a busy AI service is being retried ("Gemini busy (HTTP 503) -
  retry 2 in 8 s"). It moves per box with the AI OCR engines and per page on multi-page
  selections; a single request (one page's translation) shows a busy animation. Cancel stops
  before the next box or page (or at once while waiting to retry) and keeps what was done;
  unprocessed boxes aren't cached as read. The bar sits in the free space left of the
  right-hand panels and grows with its text.
- **Automatic retries for busy AI services** — a 429 (rate limit), 503 (overloaded) or other
  temporary server error, or a timeout, from an OCR or translation LLM (GPT, Claude, Gemini,
  Custom) is retried by itself, with growing waits (honoring the server's Retry-After), for up to
  90 s. Only if it still fails does a non-blocking message appear instead of an error dialog to
  dismiss; what was already done is kept, so running the step again continues where it stopped.
  Gemini OCR no longer leaves boxes silently empty on an API error.
- **Longer timeout for LLM OCR** — GPT, Gemini and Custom OCR requests wait 60 s instead of 20 s
  before giving up.
- **An empty LLM OCR answer no longer aborts the page** — a box the model returns no text for
  (e.g. a false detection on artwork, or a filtered response) is retried twice, then left empty
  and logged with the model's reason, and the rest of the page is still read.

## Clean (inpainting) quality

- **Flat fill for more bubbles** — text-dense bubbles and bubbles on grainy paper are filled with
  their flat background color instead of being sent to LaMa, which used to leave a faint texture.
  Bubble flatness is judged near the text, so artwork elsewhere in the bubble's box doesn't
  count against it, and the looser grain tolerance only applies to light backgrounds.
- **Hand-painted mask strokes are honored** — areas added with the brush are no longer dropped
  when they reach a bubble's edge. They're flat-filled when the surrounding background is flat
  (the usual case: text the detector missed inside a bubble), and only go to LaMa over texture or
  when an outline actually runs through the stroke.
- **Leftover letters next to bubble outlines** are flat-filled when only clean background
  surrounds them, instead of being left behind; anything touching the outline is still left
  alone so the outline itself is never smeared or thinned.

## Inpainting touch-ups

- **Eyedropper, pencil, patch eraser** — hand tools for touching up cleaned pages, each with its
  own independently remembered brush size.
- The patch eraser also fixes a reveal-pencil stroke that ran over the edge of a bubble.
- **Pencil/patch layering fixes** — a pencil correction used before a reference page's first
  reveal now merges directly into Clean's own patch(es) underneath (even when a stroke spans more
  than one, e.g. one Clean patch per text line) instead of sitting on top as a separate layer that
  blocked the real text; one used after a reveal still stays as a permanent top layer. Also fixed
  the patch eraser and reveal-pencil losing each other's work through the same "opaque rectangle
  instead of real stroke shape" root cause.

## Manual workflow fixes

- **Adding a missed bubble to a finished page keeps the finished work** — Segment no longer
  removes the page's rendered text and only masks boxes that don't have text rendered yet; on a
  partly done page, OCR only reads boxes without text and Translate only translates boxes without
  a translation, so text and translations fixed by hand aren't overwritten (with every box filled
  in, the whole page is redone as before); after translating, only text boxes whose translation
  changed are re-wrapped, keeping hand-set font sizes.
- **Re-translating keeps the live wrap** — after translating one box on a rendered page (or
  translating several pages at once), text boxes are refreshed the same way a fresh Render does:
  flowing text with automatic soft hyphens, instead of baked-in line breaks and no hyphens.
  Multi-page Render now uses the same live wrap too.
- **A newly drawn text box is selected right away**, so source/translation text typed next goes
  to it instead of to whichever box was selected before.
- **No more piled-up hidden hyphens** — re-rendering or re-translating added another invisible
  soft hyphen at every syllable break each time, so moving the cursor or deleting needed several
  key presses per break. Hyphenation now replaces the old breaks, and runs of them in existing
  projects are collapsed to one when a page loads.
- **Search / Replace opens again** — with the page list collapsed, the magnifier (and Ctrl+F)
  opened the search panel inside the hidden sidebar, so nothing appeared; the sidebar now opens
  for search and folds back afterwards.
- **Search finds hyphenated words** — plain searches ignore the invisible syllable-break hyphens in
  rendered translations, so "criterio" matches a box that wraps it as "cri-terio".
- **One Undo per pencil stroke** — a stroke over several cleaned areas used to take several undos.
- **Decimal comma accepted** in the line-spacing and outline-width boxes ("0,7" used to raise an
  error).
- **The eraser matches its preview circle** — it used to erase twice as wide as the circle shown.
- OCR, Translate and Render now log the cases where they used to stop silently, so a step that
  "does nothing" can be traced in `crash_logs`.

## Memory & performance

- **Aligned reference pages no longer pile up in memory** — each visited page used to keep its
  full-size warped reference (tens of MB) for the rest of the session; only the two most recent
  are kept now, and with several re-letter pages selected they're loaded one at a time.
- **Faster page switches on reference pages** — the reference is only read and warped when
  something needs it (reveal pencil, Render, Recognize), and its thumbnail is decoded at reduced
  size and cached, instead of both being redone on every page switch.
- **Lighter paint tools** — a pencil or reveal-pencil stroke, the eyedropper, and each step of the
  tool-size slider no longer recomposite the whole page with all its patches.
- **Automatic alignment reuses the loaded text detector** instead of building a new one per click.

## Stability fixes

Assorted general-purpose fixes made along the way: a Windows heap-corruption crash, rectangular
text boxes collapsing into ellipses, erased inpaint patches reverting after a project reload, a
broken brush-size hover preview, an image-cache desync crash, a save/navigation race, and an
unnecessary forced-login requirement.

## On the next upstream release

This branch sits well ahead of the `v2.8.9` tag it's built on, across files that are central to
the app (canvas event handling, the text item class, the rendering pipeline, the main window's
tool wiring) rather than a separate plug-in. When a new upstream tag lands, a single
`git merge <new-tag>` into this branch is the practical move — it reconciles the two histories
once, at a single merge commit, instead of replaying every commit here one at a time the way a
rebase would.
