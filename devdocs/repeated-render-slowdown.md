# Why re-rendering in the same process gets slower

Rendering the same `Document` object more than once in one CPython process gets
progressively slower: the Sphinx-built reference guide takes 5.6 s on the first
render, 5.8 s on the second, 6.5 s on the third and 7.5 s on the fourth
(+32 %), with RSS growing from 683 MB to 1469 MB. This document explains why.

**Conclusion: `Document.render()` is not re-entrant. It accumulates per-render
state that is never reset, so every subsequent render performs strictly more
work (duplicated sections, labels and index targets are laid out again), plus
growing style caches and a retained object graph from the previous render inflate
memory and garbage-collection time.** Clearing that state at the start of
`render()` makes repeated renders both flat in time and byte-identical in output
(validated, see [Proposed fix](#proposed-fix)).

Creating a **new `Document` for every render** avoids the whole problem: the
previous document is then collected in full and the render time is flat (see
[Reusing a `Document` versus creating a new one](#reusing-a-document-versus-creating-a-new-one)).

This is only a performance issue for a process that renders more than one
document, or the same document more than once. `benchmarks/compare.py` starts a
fresh process per sample, so its numbers are unaffected. Note that there is also
a correctness bug hiding here: the *second* render of a document produces a
different (wrong) PDF, even though no `RINOH_SINGLE_PASS`/`RINOH_NO_CACHE` is
needed to trigger it.

Two things this document is *not* about, to avoid confusion:

- The **convergence loop inside one `render()`** (`while True: _render_pages()`,
  "Not yet converged, rendering again...") is fine: `prepare()` runs once per
  `render()` call, so nothing is duplicated between passes, and the second pass
  is *faster* thanks to the warmed style caches (manual: 0.910 → 0.675 s,
  reference: 4.306 → 3.931 s). Both documents converge in two passes.
- A single `render()` call on a fresh document is not affected at all.

## Symptom and how it was measured

Test document: the rinohtype reference guide built by the Sphinx builder
(`doc/reference.rst`, 491 M bytecode steps, 192 pages in the output PDF), so the
figures below are for a large document; the manual behaves the same way with
proportionally smaller numbers.

The probe builds the rinohtype document once through the Sphinx builder and then
calls `document.render(...)` several times, measuring `time.process_time()`
around each call. Rendering is done in single-pass mode
(`RINOH_SINGLE_PASS=1`, `RINOH_NO_CACHE=1`, `PYTHONHASHSEED=0`) so that the
numbers are not dominated by the convergence loop, and GC time is measured with
a `gc.callbacks` hook. Objects are counted with `len(gc.get_objects())`.

Baseline, rendering the same `Document` four times:

| render | time | GC time | tracked objects | RSS | `element_styles` | `_sections` | counter items | style log entries |
|---|---|---|---|---|---|---|---|---|
| 0 | 5.63 s | 0.34 s | 3.80 M | 683 MB | 99 013 | 84 | 77 | 95 684 |
| 1 | 5.82 s | 0.45 s | 5.04 M | 916 MB | 139 829 | 168 | 154 | 100 712 |
| 2 | 6.53 s | 0.53 s | 6.15 M | 1211 MB | 186 172 | 252 | 231 | 105 772 |
| 3 | 7.46 s | 0.89 s | 7.75 M | 1469 MB | 240 337 | 336 | 308 | 110 808 |

Every one of those columns grows linearly with the number of renders, except the
page count (192) and the number of top-level document tree children (668),
which stay constant.

A `cProfile` comparison of render 3 against render 0 (14.7 s → 18.5 s under the
profiler) shows *more calls* of the same functions rather than a slower
function:

| function | render 0 | render 3 |
|---|---|---|
| `style.py:695 _get_value_lookup` | 464 861 | 794 320 (+71 %) |
| `document.py:528 get_matches` | 560 500 | 905 083 (+61 %) |
| `document.py:421 element_style` | 1 084 084 | 1 308 464 (+21 %) |
| `style.py:505 get_style` | 1 183 642 | 1 385 668 (+17 %) |
| `style.py:533 before_placing` | 2 890 920 | 3 183 394 (+10 %) |
| `style.py:1105 write_log` (cumulative) | 1.98 s | 3.54 s |

So the document is doing more work, not the same work more slowly.

## Root causes

All of the following are initialised once in `Document.__init__` and never
reset by `render()`.

### 1. `_sections` accumulates duplicate sections

`Heading.prepare()` (`src/rinoh/structure.py:141`):

```python
def prepare(self, container):
    super().prepare(container)
    container.document._sections.append(self.section)
```

`render()` calls `prepare()` on the whole tree every time, so after *n* renders
`_sections` holds *n* copies of every section (84 → 168 → 252 → 336 for the
reference guide). `_sections` drives the table of contents and the outline, and
`ListOf.flowables()` (`structure.py:367`) walks it, so every TOC/list-of entry is
created and laid out once per duplicate.

### 2. `counters` accumulates duplicate labels

`Label.prepare()` (`src/rinoh/paragraph.py:886`) appends the label to
`document.counters[category][section_id]` and derives the number from the list
length:

```python
section_counter = section_counters.setdefault(section_id, [])
section_counter.append(self)
number = len(section_counter)
```

77 counter items after one render, 154 after two, 231 after three. This is not
only more work, it is wrong: the second render numbers the chapters 6–10 instead
of 1–5, and every list-of entry appears twice (see
[Correctness](#the-output-is-also-wrong)).

### 3. `index_entries` accumulates duplicate index targets

`IndexTargetBase.prepare()` (`src/rinoh/index.py:148`) appends to the document's
index tree on every render:

```python
entry_data['targets'].append((index_term, self))
```

This is the largest accumulator in terms of work: the reference guide has
thousands of index terms, and it accounts for the style log growing by ~4 600
logged styled elements per render even when `_sections` and `counters` are
cleared. `Index.flowables()` walks the whole tree, so the index is generated
with duplicated targets and duplicated sub-entries.

### 4. The style caches grow without bound and pin elements

`Document.element_style()` (`document.py:421`) caches an `ElementStyle` per
element id and registers a weakref callback to drop the entry when the element
is collected:

```python
entry = element_styles[element_id] = ElementStyle(ref(element, forget))
```

But an entry *also* holds `computed_style`, and `ComputedStyle.styled` is a
strong reference to the element; `element_styles` is therefore self-retaining and
`forget()` never runs. `_shared_computed_styles`, `_shared_matches`,
`_match_key_ids` and `_attribute_tests_by_type` are keyed on the same identity
scheme and grow with it: about 48 000, 7 000, 7 000 extra entries per render.
Since a styled element holds its parent, each retained element pins the part of
the document tree and the layout objects that refer back to it.

### 5. `paragraph_words` pins the previous render's layout graph

`Document.paragraph_words` caches the words of each paragraph, keyed weakly on
the paragraph (`util.WeakMutableKeyDictionary`). Its entries survive as long as
the paragraph lives (i.e. as long as the document tree), and the cached tuple
holds a *strong* reference to the `document_part` or `page` of the pass that
created the words — the very object the cache uses for invalidation
(`paragraph.py:961`):

```python
key, words_and_registrations = cache[self]
if key is document_part or key is page:
    return words_and_registrations
```

Because a page holds its part, the part holds all its pages, and pages hold
their containers and PDF canvases, a single stale cache entry keeps the
*complete* layout and PDF object graph of the previous render alive: 192 pages,
~55 000 containers, ~120 000 PDF objects, ~1.2 M tracked objects and ~250 MB.
This is the dominant memory cost of re-rendering, and the reason GC time grows
(0.34 → 0.89 s per render).

Related bug: `WeakMutableKeyDictionary.clear()` **does nothing**. Its `__iter__`
yields the `id()`s stored in `self.store`, not the objects, so
`MutableMapping.clear()`'s `popitem()` looks up `self.store[id(id)]` and hits the
`except KeyError: pass` in `clear()`. Clearing the cache therefore requires
replacing the dictionary (`document.paragraph_words =
WeakMutableKeyDictionary()`). `items()`, `keys()` and `values()` are affected by
the same design.

### 6. Consequence: memory and GC time

Tracked objects grow by 1.2–1.5 M per render and RSS by ~250 MB, so the cost of
every garbage-collection pass through the heap grows (gen-0 collections: 0.34 s
in render 0, 0.89 s in render 3, i.e. from 6 % to 12 % of the render time).

## Attribution

Each row is a separate run of four renders of the same `Document`, with the
listed state cleared between renders (the clearing itself, including a
`gc.collect()`, is outside the timed region). Single measurements; expect ±0.2 s
noise.

| variant | render 0 → 3 | growth |
|---|---|---|
| baseline (nothing cleared) | 5.63, 5.82, 6.53, 7.46 s | **+1.83 s (+32 %)** |
| GC disabled (`gc.disable()`) | 5.39, 5.41, 6.03, 6.67 s | +1.28 s |
| clear `_sections`, `counters`, `front_matter`, `supporting_matter` | 5.69, 5.46, 5.99, 6.54 s | +0.85 s |
| clear the four style caches only | 5.72, 6.65, 6.47, 7.16 s | +1.44 s |
| clear **all** per-render document state | 5.61, 5.47, 5.33, 5.36 s | **−0.25 s (flat)** [^2] |
| fresh `Document` for every render | 5.82, 6.78, 5.60, 5.71 s | flat (the 6.78 s sample includes 1.5 s of GC for the previous document) |

[^2]: In this variant `paragraph_words` was cleared with `clear()`, which
    silently does nothing (see [root cause 5](#5-paragraph_words-pins-the-previous-renders-layout-graph)),
    so the time is flat but the tracked-object count still grew. The complete
    reset that also replaces the dictionary is measured in
    [Proposed fix](#proposed-fix).

So the duplicated sections/labels/index targets are the largest single
contributor (~1 s of the 1.8 s), the growing heap costs another ~0.5 s in GC,
and clearing everything eliminates the slowdown entirely.

### Reusing a `Document` versus creating a new one

A fresh `Document` per render has flat timing (5.82, 6.78, 5.60, 5.71 s; the
6.78 s sample includes 1.5 s of GC for the previous document) and the previous
documents are collected in full: after each of four renders, tracked objects were
708 485, 708 501, 708 516 and 708 531 (flat) and no previous `Document` was
alive. That is what the `rinoh` CLI and the Sphinx builder do (a fresh process or
a fresh `Document` per build), so normal usage is fine.

Within one `render()` call the second rendering pass is *faster*, not slower
(warm style caches, and nothing is duplicated because `prepare()` runs once per
`render()`).

## The output is also wrong

Rendering the reference guide twice with one `Document` and comparing the
extracted text (`pdftotext -layout`) gives 6 320 differing lines. The table of
contents of the second render lists:

```
    5   Chapter 6: rinoh
    7   Chapter 7: Sphinx Builder
   11   Chapter 8: Style Sheets
   93   Chapter 9: Standard Document Templates
   99   Chapter 10: API Documentation
   ...
    163  Python Module Index          <- second copy of the back matter
    165  Index
```

i.e. duplicated entries and chapter numbers that continue from the first render
(because `number = len(section_counter)`). Duplicated list-of and index entries
follow from the same accumulators. This is a latent correctness bug: anything
that renders a document twice (a doc build that reuses the `Document`, a
long-running service, a test) silently produces a wrong PDF.

Note that this is *not* the convergence loop inside `render()`
(`while True: _render_pages()`): the bug reproduces with `RINOH_SINGLE_PASS=1`
as well.

## Proposed fix

Reset the per-render state at the start of `Document.render()`, before
`build_document()`/`prepare()` repopulate it [^1]:

```python
def _reset(self):
    """Discard the state a previous rendering pass left behind"""
    self._sections.clear()
    self.counters.clear()
    self.index_entries.clear()
    self.front_matter.clear()
    self.supporting_matter.clear()
    self.elements.clear()
    self.references.clear()
    self.page_references.clear()
    self.page_elements.clear()
    self.element_styles.clear()
    self._shared_computed_styles.clear()
    self._shared_matches.clear()
    self._match_key_ids.clear()
    self._attribute_tests_by_type.clear()
    self._attribute_tests = None
    self._glossary.clear()
    self._glossary_first.clear()
    # WeakMutableKeyDictionary.clear() is broken (see above); replacing the
    # dictionary also drops the previous render's pages, which the cached
    # words keep alive
    self.ids_by_element = WeakMutableKeyDictionary()
    self.paragraph_words = WeakMutableKeyDictionary()
    self.style_log = None
    self.backend_document = None
```

[^1]: `supporting_matter[name].extend(...)` in `flowable.py:503` registers the
    same flowables again on every render, which is harmless once the list is
    cleared; without clearing it duplicates them.

Called at the top of `render()` (before `build_document`), this was validated
with a probe that renders the reference guide four times:

| render | time | tracked objects | RSS | sections | counter items |
|---|---|---|---|---|---|
| 0 | 5.41 s | 3 501 259 | 706 MB | 84 | 77 |
| 1 | 5.31 s | 3 501 274 | 750 MB | 84 | 77 |
| 2 | 5.32 s | 3 501 274 | 779 MB | 84 | 77 |
| 3 | 5.32 s | 3 501 274 | 807 MB | 84 | 77 |

No page of a previous render is still alive after the reset (0 of 192), and in a
separate run (default, multi-pass rendering) the second render's PDF is
**byte-identical** to the first (same 2 348 794-byte file, zero `pdftotext` diff
lines). The remaining ~25 MB RSS growth per render is allocator fragmentation;
the object count is constant.

Alternative framing: make the split explicit, e.g.
`Document.prepare()` + `Document.render_pages()` (a fresh `Document` per build,
as the `rinoh` CLI does, is the only currently supported usage). If `Document`
is not meant to be reusable, `render()` should refuse to run twice instead of
silently producing wrong output.

A regression test would render a document twice in one process and compare the
PDFs (the current regression suite always renders in a fresh process, which is
why this went unnoticed). `tests_regression/rst/` has no test with a table of
contents *and* an index yet, so a small Sphinx project or a new `.rst` test with
a contents directive, a numbered figure and an index entry would be needed.

## Retainment: `paragraph_words`

The full previous render's layout and PDF graph is kept alive by
`document.paragraph_words` (see [root cause 5](#5-paragraph_words-pins-the-previous-renders-layout-graph)).
This is how it was found, since the referrer chain was misleading:

- deleting the `Document`'s attributes one at a time freed nothing, because
  several independent paths lead to the graph;
- a breadth-first search from `document.document_tree` over 2.3 M objects did not
  reach the old pages;
- walking the referrers of the old parts, pages, containers and PDF objects
  always stayed *within* that graph plus bound methods of
  `util.WeakMutableKeyDictionary`;
- dropping the attributes cumulatively, collecting garbage after each step,
  released the graph only when `paragraph_words` was dropped — and then all 192
  pages of the previous render disappeared at once, together with ~1.2 M objects
  and ~250 MB.

The direction of the reference is the cache entry holding the page, not the
other way around, which is why the search from the tree and from the pages came
up empty. Note that `WeakMutableKeyDictionary.clear()` silently doing nothing was
the reason this stayed hidden in the first version of this investigation:
clearing the cache the obvious way had no effect at all.

## Reproducing

The probes are throw-away scripts written in `/tmp` during the investigation and
are **not** part of this repository; they only need `PYTHONPATH=src` and the
`.venv` dependencies, so they can be re-created from this table:

| script | what it does |
|---|---|
| `rerender.py <mode> <doc> <n>` | renders `n` times, reports time, GC time, object count, RSS, cache sizes; modes `same`, `sections`, `caches`, `reset`, `all`, `fresh`, `nogc`, `types` |
| `passes.py <doc>` | times each rendering pass of a single `render()` |
| `final_fix.py` | four renders with the complete reset applied between renders |
| `fresh_clean.py` | four renders, each with a fresh `Document` (checks collectability) |
| `cumulative.py` | drops `Document` attributes cumulatively to find what retains the graph |
| `prof.py <doc> <render indexes>` | `cProfile` of individual renders |
| `twice.py` / `twice_reset.py` | renders twice (with/without the reset) and dumps PDFs for text comparison |
| `allsites.py` | `tracemalloc` snapshot diff between two renders |
| `who.py`, `pageroot.py`, `frontier.py`, `climb.py` | referrer/retention experiments |
