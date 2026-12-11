# Rendering speed: PyPy vs CPython

Benchmark of rinohtype's rendering speed under PyPy, compared against CPython
with `benchmarks/compare.py`. Date: 2026-11-27, tree `dfd0af69` + the changes
listed below.

Follow-up: the two benchmark changes from this investigation are in `main` as
`a2683f0e` ("benchmarks: run on other interpreters than CPython"), and the
rinohtype bug it uncovered was fixed in `88474cf7`.

## TL;DR

PyPy 8.0.1 is slower than CPython 3.14 for every measurement, and the gap grows
with the size of the document:

| measurement | CPython 3.14.4 | PyPy 8.0.1 (3.12) | PyPy vs CPython |
|---|---|---|---|
| `fonts` (load + use every installed font) | 0.150 s | 0.301 s | 2.0x slower |
| `render` (refmanual.rst) | 0.323 s | 1.029 s | 3.2x slower |
| `manual` (Sphinx user manual) | 1.065 s | 3.104 s | 2.9x slower |
| `reference` (Sphinx reference guide) | 5.652 s | 80.798 s | 14.3x slower |

Warming up the JIT does not close the gap: even after five renders in the same
process, PyPy stays ~2.4x slower on `refmanual.rst`. Rendering the reference
guide more than once in one PyPy process degrades catastrophically (77 s for the
first render, 293 s for the second render of a *fresh* document object). See
[Repeated renders in one process](#repeated-renders-in-one-process).

The single-pass numbers are what `benchmarks/compare.py` measures: every sample
runs in a fresh process, so the JIT gets no warm-up. That is the relevant
scenario for the `rinoh` command-line tool (one document per invocation), but
not for a long-running process that renders many documents.

## Environment

- Apple M1 Max (8P + 2E cores), 32 GB, macOS 27.2, arm64.
- CPython: `3.14.4` in `.venv` (project venv, Sphinx 9.0.4).
- PyPy: `PyPy 8.0.1` with Python `3.12.15`, installed with
  `pyenv install pypy3.12-8.0.1` (the latest PyPy release). Virtualenv in
  `.venv-pypy` (Sphinx 9.1.1).
- Both environments have the same six `rinoh-typeface-*` packages installed
  (`dejavusans`, `dejavuserif`, `texgyrecursor`, `texgyreheros`,
  `texgyrepagella`, `texgyreschola`) → the same 37 font files, so the `fonts`
  measurement measures the same work.
- Medians of 5 samples, 1 discarded warm-up sample (`--repeat 5 --warmup 1`).
  The runs for the two interpreters were done sequentially, not in parallel.

### Setting up the PyPy environment

```bash
pyenv install pypy3.12-8.0.1
~/.pyenv/versions/pypy3.12-8.0.1/bin/pypy3 -m venv .venv-pypy
.venv-pypy/bin/python -m pip install -e . "Sphinx>=8.1" \
    sphinx-immaterial sphinxcontrib-autoprogram \
    rinoh-typeface-dejavusans rinoh-typeface-texgyreschola
```

`sphinx-immaterial` and `sphinxcontrib-autoprogram` are needed because
`doc/conf.py` imports/loads them, and `benchmarks/compare.py` builds the manual
and reference guide through Sphinx (the build happens outside the measured
region). The math extras (`ziamath`, `cairosvg`) are not needed: neither
`doc/manual.rst` nor `doc/reference.rst` contains math.

### Running the benchmark

```bash
.venv/bin/python benchmarks/compare.py --repeat 5 --warmup 1
.venv-pypy/bin/python benchmarks/compare.py --repeat 5 --warmup 1
```

The comparison is between two runs, because `--baseline` compares against a git
revision, not against another interpreter. Keep the runtimes separate: run them
sequentially so that they don't compete for CPU.

Raw output, CPython (`fonts`, `render`, `manual`, `reference` and the three
deterministic bytecode-step counts):

```
fonts           median 0.150 s (min 0.146 s, max 0.155 s)
render          median 0.323 s (min 0.313 s, max 0.333 s)
steps           median 26,944,649 steps
manual          median 1.065 s (min 1.045 s, max 1.097 s)
manual-steps    median 97,882,535 steps
reference       median 5.652 s (min 5.490 s, max 5.759 s)
reference-steps median 490,800,842 steps
```

Raw output, PyPy:

```
PyPy does not support counting bytecode steps; skipping the steps measurements

fonts           median 0.301 s (min 0.297 s, max 0.312 s)
render          median 1.029 s (min 1.019 s, max 1.056 s)
manual          median 3.104 s (min 3.055 s, max 3.211 s)
reference       median 80.798 s (min 79.937 s, max 82.911 s)
```

## Changes needed to run the benchmark on PyPy

Three things blocked the benchmark on PyPy. The first two are benchmark-only;
the third was a genuine bug in `src/rinoh/structure.py`.

### 1. `tracemalloc` is imported at module level (benchmark)

`benchmarks/refmanual.py` imported `tracemalloc` at the top, but PyPy has no
`_tracemalloc` C module:

```
ModuleNotFoundError: No module named '_tracemalloc'
```

Every `compare.py` worker that renders a document imports `refmanual` (the
`render`, `steps` and document measurements), so those measurements all failed.
The import is now local to `measure_under_tracemalloc()`.

### 2. `sys.monitoring` does not report instruction events (benchmark)

PyPy 8.0.1 ships a `sys.monitoring` module, but `INSTRUCTION` events are not
emitted: enabling them for a 1000-iteration loop yielded 12 callbacks instead of
tens of thousands. The `steps`, `manual-steps` and `reference-steps`
measurements would therefore report meaningless numbers.

`compare.py` now has `supports_bytecode_steps()` (CPython + `INSTRUCTION`
event) and skips the steps measurements on other interpreters, with a note on
stderr, so the timings can still be compared between interpreters. The step
counts remain the most reliable metric *within* one interpreter: on CPython they
are identical to the digit between runs (e.g. 26,944,649 ± a few hundred due to
the checkout path).

### 3. `List.index` compared list items by value → infinite recursion (bug)

Rendering the user manual under PyPy raised a `RecursionError` after ~5000
nested frames, all in `rinoh/style.py`:

```python
class Styled(DocumentElement, Configurable, metaclass=StyledMeta):
    def __eq__(self, other):
        return type(self) == type(other) and self.__dict__ == other.__dict__
```

The recursion came from `List.index()` (`src/rinoh/structure.py`), which locates
a list item among its siblings:

```python
takewhile(lambda li: li != item, self.children)
```

`Styled` equality compares the whole `__dict__`, and styled elements refer back
to each other: a `ListItem`'s dict holds its `ListItemLabel`, whose dict holds
the list item again (via `parent`), and both hold the parent `List`. Dict
comparison of such a cycle recurses until the recursion limit is hit.

CPython survives this by accident: `PyObject_RichCompareBool` returns true
immediately when both operands are the same object, so the cyclic value is
never compared by value. PyPy's dictionary comparison has no such identity
shortcut, so it descends into the cycle.

Fix: compare by identity, which is also what the code means — it looks for the
position of *this* list item among its siblings:

```python
takewhile(lambda li: li is not item, self.children)
```

This was the only call site that reached `Styled.__eq__` while rendering the
manual (verified by tracing the outermost `__eq__` call). Note that
`Styled.__eq__` remains hazardous in general: it deep-compares object graphs
that contain cycles. Any other call site that compares two distinct styled
elements by value can recurse indefinitely depending on the element type and on
the interpreter's dict comparison order.

Verified with the full test suites:

- `pytest tests/` → 157 passed.
- `pytest tests_regression/` → 102 passed, 1 skipped, with `test_rst[math]`
  deselected. Two tests fail (`test_rst[math]`, `test_sphinx[ref]`), but both
  fail identically on the unmodified tree (checked with `git stash`), so they
  are pre-existing and unrelated. No PDF output changed: no test that passes on
  the unmodified tree changed its output.

A regression test for this fix is not included, and cannot be: on CPython the
old code short-circuits by identity, so a value comparison of the same object
never descends into the cycle. The failure *is* caught by the existing
`enumerated_list` and `hide_list_item_label` regression tests when they run on
PyPy, which is how it surfaced here. The fix landed in `main` as
`88474cf7` ("Ordered List: identify list items by identity, not equality").

## Repeated renders in one process

`compare.py` measures a single render in a fresh process, so the JIT never warms
up. To separate "slow because of JIT warm-up" from "slow, period", the same
document was rendered repeatedly in one process (CPU time, single-pass render,
`RINOH_SINGLE_PASS=1 RINOH_NO_CACHE=1 PYTHONHASHSEED=0`).

`refmanual.rst`, one document object, six renders:

| render | CPython | PyPy |
|---|---|---|
| 0 | 0.326 s | 1.036 s |
| 1 | 0.193 s | 0.551 s |
| 2 | 0.224 s | 0.505 s |
| 3 | 0.241 s | 0.572 s |
| 4 | 0.232 s | 0.584 s |
| 5 | 0.240 s | 0.770 s |

PyPy gains ~1.9x from warming up but remains ~2.4x slower than CPython. rinohtype
runs mostly inside C code (`struct`, dict/list operations, file I/O, the PDF
writer), where the JIT cannot help; the pure-Python parts that the JIT does
optimize are apparently not dominant.

Sphinx-built documents, three sequential renders:

| document | CPython | PyPy |
|---|---|---|
| `manual` | 0.974, 0.798, 0.823 s | 3.008, 2.045, 2.878 s |
| `reference` | 5.326, 5.474, 6.861 s | 81.437 s, then >240 s (timeout), >240 s (timeout) |

For the reference guide, the *second* render in the same PyPy process takes
longer than 240 s instead of ~81 s. This is not a property of reusing the
document object: constructing a **fresh** document from the Sphinx doctree and
rendering it as the second render in the process took 292.9 s (first render in
that process: 77.8 s). CPython in the same setup: 5.3 s and 5.5 s.

So the degradation is process-level accumulation, not document-level. Likely
candidates are caches that live longer than one render (the stylesheet and
document caches added for the 0.5.7 performance work, keyed on styled elements
and styles, holding on to elements of previously rendered documents) combined
with PyPy's GC behaviour on a large object graph. This was not investigated
further; it does not affect the `compare.py` numbers, which use a fresh process
per sample, but it would affect a long-running process that renders many
documents.

## Conclusions

- PyPy is not an attractive target for rinohtype today: 2-3x slower on small and
  medium documents, and 14x slower on the reference guide, which is dominated by
  Python-level work that PyPy executes slower here rather than faster.
- A warmed-up JIT does not change the picture for a single-document workload,
  and a CLI invocation never warms up at all.
- The exercise did surface two real interoperability problems: the infinite
  recursion in `List.index` (fixed) and the pathological slowdown of repeated
  renders in one PyPy process (not investigated).
- PyPy 3.12 also lacks `_tracemalloc` and functional `sys.monitoring`
  instruction events, so the `--instructions`/`--bytecode-steps` memory and
  step metrics of `benchmarks/refmanual.py` and `benchmarks/compare.py` are
  CPython-only.

## Follow-ups (not done)

1. Investigate what accumulates across renders in one process (measure RSS and
   the size of the stylesheet/document caches after each render on both
   interpreters). This affects CPython too: 5.3 → 6.9 s over three renders.
   *Done for CPython: see
   [repeated-render-slowdown.md](repeated-render-slowdown.md). The accumulation is
   in `Document.render()` (duplicated sections, labels and index targets, plus
   unbounded style caches), and clearing it makes repeated renders flat.*
2. Consider making `Styled.__eq__` safe on cyclic object graphs (compare
   attributes explicitly, or exclude back-references such as `parent`). It is
   currently a latent `RecursionError` whose trigger depends on the
   interpreter's comparison order.
3. Determine why `test_rst[math]` and `test_sphinx[ref]` fail on this machine.
   They fail on the unmodified tree as well, so they are unrelated to this
   work, but they hide real failures in the regression suite. The `math`
   failure is the more likely candidate for a dependency-version problem
   (`ziamath`/`cairosvg` pin math, and math rendering was recently touched).
