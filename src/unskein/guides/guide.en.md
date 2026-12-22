# unskein {version} — usage guide

## What unskein does

unskein reads the imports of a Python project and builds a graph of its modules.
From that graph it measures how coupled each module is, finds dependency cycles
and tangles, and writes a Markdown report. With an AI model configured, the
report also gets a short interpretation: a summary, a health rating and the
problems worth looking at.

The graph and the metrics never depend on the AI: they are computed the same
way on every run. The AI only interprets numbers the graph already produced.

This version analyzes **Python only**, at **module level** (one node per
`.py` file). It does not look inside classes or functions, check for
vulnerabilities or draw an architecture map.

## Installation and first scan

```bash
pip install unskein          # or: uv tool install unskein / pipx install unskein
unskein scan path/to/project --no-ai
```

`--no-ai` gives the full deterministic report without calling any model. No
config file is needed: every setting has a default.

Monorepos need no configuration: every `pyproject.toml`, `setup.py` or `setup.cfg`
marks a distribution and its files are named the way Python imports them
(`enterprise/litellm_enterprise/x.py` is `litellm_enterprise.x`), so imports between
workspace members count as internal. Code that no distribution ships and nothing imports
(CI, examples, tooling) is listed apart as *scripts*: it does not count in Ca, metrics or
findings (except layers) and shows up as *consumers* of the modules it uses. To keep
folder-based naming, `[analysis] source_roots` turns the detection off.

## Reading the report

- **Summary**: modules, internal dependencies and cycles, the most coupled
  module and, if any, the tangles.
- **General metrics**: counts of modules, dependencies, cycles, tangles, hidden tangles and
  warnings.
- **Packages**: the same coupling measured between packages, which gives the overview a
  table of modules cannot (shown when the project has two or more). A module belongs to the
  package it sits in, named by at most the first `package_depth` segments of its name (`core.db`
  and `core.http` are both in `core`); modules that are in no package, such as a top-level
  single file, go to `(root)`. By default the depth is automatic: it starts at 1 and goes one
  level deeper when the whole project is a single top-level package; a number in
  `package_depth` fixes it. Ca and Ce count other packages, not modules, and imports inside
  one package do not count. Below the table, the largest dependencies between packages with
  their number of imports. Both are shown, and given to the AI, even with
  `[findings] enabled = false`.
- **Distributions**: only in monorepos with two or more named distributions (or when one
  imports code no distribution ships). Per distribution: its modules, which others it
  really imports and whether it can be installed alone, without extras, with no failing
  import; if not, the `file:line` that prevents it. Each import between distributions counts
  as *required* (at import time), *lazy* (inside a function) or *guarded* (in the body of a
  `try` that catches `ImportError`, `ModuleNotFoundError`, `Exception` or a bare `except:`
  and does not end in `raise`, or of `with contextlib.suppress(...)` for those errors); guarded imports are optional by
  contract and never prevent installing it. Declared dependencies are read from
  `[project] dependencies` and its extras, `[tool.poetry]` (dependencies and extras) and
  `setup.cfg`. A dependency listed only in a dependency group (`[dependency-groups]`, Poetry
  groups) counts as undeclared, since no installer installs groups with the package; the
  finding says which group lists it. With `dynamic = ["dependencies"]` or
  only `setup.py` they are unknown, and that distribution is never the source of an
  undeclared dependency. Two manifests with the same name give a warning, and only the
  shallower one keeps it. Each finding between
  distributions comes with a **Fix** you can copy (the line to add and the manifest it goes
  in). It is computed even with `[findings] enabled = false`.
- **Namespace packages**: a directory with code but no `__init__.py` (PEP 420) is a
  namespace package. When a module imports it, it appears in the graph with no file and
  Ce 0, marked *(namespace package)*, counted apart in the summary and the general
  metrics, and outside the module findings (it can still be the target of a layer
  violation). `import a.b` followed by `a.b.c.f()` depends on `a.b.c`. When the
  namespace has no regular package above it (`google/cloud/` with no `__init__.py`), other
  distributions can complete it: what the project lacks there stays a warning, never a
  finding.
- **Compiled extensions and stubs**: a module with no `.py` that exists as a binary
  (`.so`, `.pyd`), a Cython source (`.pyx`), a `[tool.maturin]` `module-name` or only a
  `.pyi` stub appears in the graph marked *(compiled extension)* or *(stub only)*, with
  its exact Ca and its Ce as `?`: what compiled code imports cannot be seen (the imports of
  a `.pyi` are types, not dependencies). `from pkg import _native` and
  `from pkg._native import X` reach the same node, with no warning. The **Native boundary**
  section says, per module, what proves it, how packaged code uses it (required / lazy /
  guarded / type-only) and whether it works without it; a binary nothing imports is not
  listed. `.gitignore` does not apply to stubs and binaries (a `.so` built in place is
  usually git-ignored, yet it exists); `.unskeinignore` and `--exclude` do. A name under
  compiled code is never reported as a missing module: the extension may provide it.
- **Most coupled modules**: the top 10% by `Ca + Ce` (up to 15 rows).
  - **Ca** (afferent coupling): how many modules import this one. High Ca
    means many modules break if it changes.
  - **Ce** (efferent coupling): how many modules this one imports. High Ce
    means it breaks when any of them changes.
  - **Instability** = `Ce / (Ca + Ce)`, from 0 (stable, others depend on it)
    to 1 (unstable, it depends on others).
  - **Impact**: how many modules depend on this one, directly or indirectly: what a change
    to it can reach. Shown for the modules listed and for bottlenecks.
- **Dependency cycles**: modules that end up importing themselves when the code is
  imported (imports at module level).
  - **Tangles** come first: groups where every module reaches every other one.
    Their size is exact, even when the cycle list is cut short.
  - **Cycles** are then listed as example loops, at most 100; the report says
    when the search stopped at that limit.
  - **Hidden coupling** lists groups that depend on each other, or groups larger than a
    tangle above, only once imports inside functions or under `TYPE_CHECKING` are counted.
    Those imports do not fail at import time, but they are still design coupling, and
    they count in every other number of the report.
- **Findings**: rules computed from the graph, shown also with `--no-ai`. Each kind has
  one explanation and one recommendation, then its modules with the numbers behind
  them (at most 10 per kind):
  - **Unstable dependency**: a module others rely on imports a much more unstable one.
  - **Bottleneck**: high Ca and high Ce at once, so changes flow in and out.
  - **Orchestrator with many dependencies**: far more imports than the rest; normal for
    entry points and use cases.
  - **Orphan module**: imports no project module and is imported by none: dead code or an
    entry point run from outside the code.
  - **Layer violation**: only when you declare `[layers]`: a module of a lower layer
    imports one of a higher layer.
  - **Undeclared dependency**: a distribution in the repository imports another one its
    manifest does not declare; installed alone, it fails on import.
  - **Optional dependency used as required**: declared only in an extra, but imported at
    load time without `try`/`except ImportError`.
  - **Import of unpackaged code**: imports code that no distribution ships (it only exists
    in the repository).
  - **Import of a module that does not exist**: packaged code imports, at load time or in
    a function and unguarded, a project module that does not exist; it raises `ImportError`
    when it runs. `TYPE_CHECKING`, guarded and test imports stay warnings. The fix names the
    module that defines the symbol, or says that none does.
  - **Optional extension used as required**: the code guards the import of a compiled (or
    stub-only) module in one place, because it expects it can be missing, and imports it
    unguarded elsewhere, where it raises `ImportError` when it is missing. It lists the
    unguarded `path:line` (up to five, with the total); the fix is to guard them the same
    way or to drop the fallback. A name taken from a facade that imports it in such a `try`
    counts as guarded too.
    It does not follow control flow: an earlier check (`if available():`) is not seen.
  - **Wildcard import** (only with `--star-fixes`, see "Star imports and `--star-fixes`"):
    one finding per module imported with `from x import *` outside a package facade, with
    the explicit import to write for each statement when unskein can prove it safe, and
    the reason when it cannot.
  - **API leak** (only with `--api-leaks`, see "API leaks and `--api-leaks`"): code outside
    a package that imports what the package keeps internal, or goes around a facade that
    already offers the name, with the import to write instead when unskein can prove it safe,
    and the reason when it cannot.
  - **Cycle between distributions**: distributions that import each other; it says which
    edge to cut.

  Thresholds are relative to the project (percentiles, with an absolute minimum) and can
  be tuned in `[findings]`. Findings never change the exit code.
- **Problems flagged (AI)**: only with a model configured. Each problem has a
  severity (`low`, `medium`, `high`), the modules involved and a
  recommendation. Problems naming modules that do not exist are discarded, and
  the report says how many.
- **Analysis warnings**: files skipped or imports that could not be resolved
  (star imports outside package facades: not analyzed unless you pass `--star-fixes`, and
  with it only those whose names cannot be known, because the module was not parsed or
  computes its `__all__`; relative
  imports beyond the top package, files too large, unparseable or too slow to parse,
  re-export cycles or chains too long; an `[api]` contract declared while `--api-leaks` is off).
  A warning never stops the analysis.

Imports through a package's `__init__.py` are followed to the module that
defines the name, so a cycle hidden behind a facade still shows up. That includes
`import pkg as p` followed by `p.name`: the dependency goes to the module that defines
`name`, unless the way `p` is used cannot be followed (it is passed around,
reassigned or written to), in which case it stays on the package. `from x import *` inside a package's
`__init__.py` is followed too.

## `scan` options

```bash
unskein scan [PATH] [options]
```

| Option | What it does |
|---|---|
| `PATH` | Folder to analyze (default: current folder). |
| `--no-ai` | Skip the AI interpretation. |
| `--exclude PATTERN` | Skip more paths, gitignore syntax (repeatable). |
| `--min-severity low\|medium\|high` | Lowest AI problem severity to show. |
| `--include-tests` / `--no-include-tests` | Also analyze test code (off by default). |
| `--findings` / `--no-findings` | Show or hide the findings section (shown by default). |
| `--follow-symlinks` / `--no-follow-symlinks` | Follow symlinked folders (off by default). |
| `--star-fixes` / `--no-star-fixes` | Work out the explicit import for each `from x import *` (off by default; see "Star imports"). |
| `--api-leaks` / `--no-api-leaks` | Report imports that reach into what a package keeps internal, with the import to write instead (off by default). |
| `--encoding NAME` | Fallback encoding for files that declare none. |
| `--lang es\|en` | Report language. |
| `-o`, `--output FILE` | Also save the Markdown report to a file. |
| `-v`, `--verbose` | Show progress, duration and peak memory. |
| `--log-file FILE` | Also write debug logs to a file. |
| `--api-key KEY` | Only for quick tests: it stays in your shell history. |

Examples:

```bash
unskein scan . --no-ai -o report.md          # save the report
unskein scan . --exclude "migrations/"       # skip every migrations/ folder
unskein scan . --min-severity high           # only high-severity AI problems
```

Other commands: `unskein init` and `unskein config save` (see Configuration), `unskein guide` (this
guide, `--lang` to pick its language; `unskein guide > guide.md` saves it) and
`unskein --version`.

## Star imports and `--star-fixes`

`from x import *` hides which names a module takes from `x`. By default unskein does not
work them out: it lists each one as a warning ("Star imports not analyzed") and the scan
costs nothing extra. Pass `--star-fixes` (or set `star_fixes = true` under `[analysis]` in
`.unskein.toml`) and it works out, for every star import, the explicit import to write:

```bash
unskein scan . --no-ai --star-fixes
```

The report then has a "Wildcard import" finding per module that others import with `*`:

```
- `app.types` (5 modules, 5 statements; they use 0 to 4 of 4 names; 1 uses nothing)
  - `app/api.py:1`: `from app.types import A, B`
  - `app/dead.py:1`: remove (it uses nothing; the line loads `app.types` when imported, ...)
  - `app/m.py:1`: no safe fix: `app.b` may leave `Foo` unbound when the star runs (...)
```

How to read and use it:

- **The fix is only given when unskein can prove it safe**, using the whole project: the
  names the module reads, the ones other modules import from it or read as its attributes,
  and the ones that pass on to modules that star-import it. When in doubt a name is kept.
  A module used by itself, loaded with `importlib.import_module`, or re-exported by a
  package without `__all__` (public API) keeps every name.
- **"No safe fix"** says why instead of guessing: a name may be unbound when the star runs
  (it is defined under `TYPE_CHECKING`, inside an `if`, or deleted), the two modules import
  each other, or the module reads a submodule that another module may have imported.
  Review those by hand.
- **"Remove"** means the statement needs no name. The line still loads the module when it
  is imported, so removing it also drops that module's load-time effects: check it.
- **Before applying the fixes**, run with `--include-tests` (a test may import a name
  through the module) and analyze the project root, not a package folder, so unskein
  recognises your packaged code.
- unskein never edits your files: you copy the line.
- **Cost**: it rereads the modules involved. On a project of about 2,900 modules the scan
  took 15 to 20 % longer; with the option off it costs nothing.
- **Limits**: names read through `eval`, `globals()` or a computed `getattr` are not seen.

## API leaks and `--api-leaks`

A package has a public side and an internal one. When code outside it — another
top-level package, another distribution, a script or a plugin — imports the internal
side, the owner cannot refactor without breaking it. unskein reports those imports as
the **API leak** finding. It is off by default; it adds about 0.05 s (around 2 %) to a
scan of a project of 2,900 modules, because it resolves the module every import wrote
and proves each fix.

```
unskein scan . --no-ai --api-leaks
```

You can also set `api_leaks = true` under `[analysis]` in `.unskein.toml`
(`--no-api-leaks` overrides it).

What counts as internal, in this order:

1. `[api]` in `.unskein.toml`. The longest matching prefix between `public` and
   `internal` decides a module.
2. Otherwise, a module with a `_private` segment in its name.
3. Otherwise it is public. Importing it is still reported as *bypassed* when a package
   above it already offers the same name (`from lib.core.logger import Logger` when
   `from lib import Logger` works).

```toml
[api]
public = ["app.internal.contracts"]   # an exception inside an internal prefix
internal = ["app.internal"]
```

Imports inside the same top-level package are never leaks (use `[layers]` for those).
A statement that already goes through the facade (`from lib import Logger`) is never
reported, even though the graph points at the module that defines the name. A private
*name* taken from a public module (`from lib.util import _helper`) is not a leak: the
rule is about modules.

The report has one entry per module with each statement underneath:

```
- `lib._private` (internal by naming convention; 2 consuming modules; 2 statements from app 2)
  - `app/a.py:2`: no safe fix: nothing offers `SECRET`; the owner decides
  - `app/b.py:2`: no safe fix: it imports a module, not a name
- `lib.core.logger` (bypassed: a package above it offers the name; 1 consuming module; 1 statement from app 1)
  - `app/a.py:1`: `from lib import Logger as L`
```

A fix such as ``from lib import Logger as L`` is shown only when unskein can prove it safe:
the statement is a plain `from x import name`; the facade is an ancestor package (importing it
loads nothing the original did not); every module the name passes through imports it with one
plain `from x import name` directly in its body — not in an `if`, a function or a class, not
under another name, not rebound, deleted or written through `globals()` — and no submodule of
the facade has that name; the facade does not import your module while it loads. Otherwise the
entry says why: *nothing offers the name* (the owner decides: declare it public in `[api]`, or
stop depending on it), *only a package that is not an ancestor offers it*, *the facade imports
this module when it loads*, *the facade imports it inside a `try`*, *inside an `if`, a function
or a class*, *under another name*, *the facade binds the name again*, or *it imports a module,
not a name*. A facade that only imports the name conditionally or under another name does not
offer it, so going around it is no leak. unskein never edits files: copy the line. A statement
that imports several names is judged name by name: move the ones with a fix and leave the rest.

What it cannot see: names a facade serves from a module-level `__getattr__` (lazy loading), a
function the facade calls while loading that imports your module, `importlib` calls, and code
elsewhere that assigns an attribute of the facade (`lib.Name = ...`).

With `api_leaks` off and an `[api]` table declared, the report warns "`[api]` contract not
checked", so a contract nothing enforces does not go unnoticed.

## Untangling: `untangle`

`unskein untangle [PATH]` plans which imports to cut to undo each tangle. For every
tangle it lists the imports to cut, the cheapest refactoring step for each one and the
evidence behind it (file, line and imported symbols), then simulates the result:
tangles, cycles and the coupling of the affected modules before and after.

The steps, cheapest first: move under `TYPE_CHECKING` (names only used in annotations),
import from the defining module (the import goes through a package's `__init__.py` that
does not define the name itself), lazy import (names only used inside functions, or in
annotations too when the module has `from __future__ import annotations`), move the
symbol (one or two symbols imported), extract a shared module, and review the package
structure (a package importing its own submodule, only when nothing else breaks the
cycle). With `--all-edges` only the structural steps are offered, since a lazy or
`TYPE_CHECKING` import keeps the coupling. Neither is offered when another module reads
one of the names through the source module (`from a import Thing`, `a.Thing`, `from a
import *`): the name would no longer exist there. The cuts come from a heuristic and the
simulation is optimistic: read it as a plan to review.

Like `scan`, `untangle` honors the `exclude` and `include_tests` settings of
`.unskein.toml`. When some file could not be parsed, the plan says how many analysis
warnings there were; `unskein scan` shows them in detail.

- `--all-edges`: also untangle hidden coupling (imports inside functions or under
  `TYPE_CHECKING`).
- `--max-tangles N`: how many tangles to detail, largest first (default 5).
- `--prove`: apply the cuts to a temporary copy of the project and check, cut by cut, that
  the import is gone (`LAZY` and `TYPE_CHECKING` cuts; nothing is executed).
- `--run`: with `--prove`, also import the tangle's modules before and after in isolated
  subprocesses. It runs code of the analyzed project.
- `--python PATH`: interpreter for `--run` (default: the one running unskein).
- `--output FILE` / `-o FILE`: also save the Markdown plan.
- `--lang es|en`: output language.

Exit codes: 0 when the plan was built (with or without tangles), 1 for usage errors,
3 for internal errors. `untangle` never calls the AI.

## Proving the plan: `--prove`

`unskein untangle --prove` takes the cuts of the plan and checks them instead of just
proposing them. It copies the project to a temporary directory, applies each cut that can
be applied mechanically, analyzes the copy again and reports, per cut, one verdict in a
new `Proof` column. Your project is never modified.

| Verdict | Meaning |
|---|---|
| Proven | The cut was applied to the copy and the re-analysis no longer sees the dependency. |
| Not proven | The cut was not applied; the reason says why. |
| Broken | The cut was applied and did not work: the dependency remains, or (with `--run`) a module stopped importing. |

Four steps are rewritten: the lazy import (the statement moves into every function that
reads its names), `TYPE_CHECKING` (the statement moves under `if TYPE_CHECKING:`, adding
`from typing import TYPE_CHECKING` once per file), postponing annotations (the file gets
`from __future__ import annotations` and the import then moves as one of the two above),
and importing from the defining module when a module reads `pkg.X` while it loads and `X`
is a class or function that the package re-exports once, plainly, and that nothing in the
project assigns, deletes or sets by string (`pkg.X = ...`, `setattr(pkg, "X", ...)`). Reads
of `pkg` inside functions keep `import pkg`, moved into those functions. A whole-module
`import pkg` that is only read inside functions is planned as a lazy import, not as a
bypass. A plain `import pkg` inside `pkg.sub` is a lookup of a package Python has already
loaded, so it moves even when a class that reads it is built while the module loads.
Moving a symbol, extracting a module and reorganizing a package are design decisions: "Not
proven" with "needs design", or with the smell they show: "the base class knows its
subclass" (a base imports a class that inherits from it) or "copies at import time a setting
that can change" (`x = pkg.setting` at class or module level, where the package assigns
`setting` plainly). A "Design smells found" list in the report names them with the classes
or settings involved.

A cut is also "Not proven" when the rewrite would not be safe: the import is not at module
level (inside `try`, `if`), it shares its line with another statement, it is a star
import, the name is read while the module loads (module level, decorators, defaults, class
bodies, annotations that Python evaluates), no function reads it, the name is bound again
(an `import pkg.sub` next to `import pkg` does not count; an `import pkg.sub as pkg` does; a
function that already imports the name before reading it is left alone) or a function
reuses it as a parameter, assignment, `global`, `def`, `class`, `except as`, `match` or
`del`, a call can write the module namespace (`globals()`, `exec`, `vars()`,
`vars(sys.modules[__name__])`; `vars(obj)` on another object is fine), it is listed in
`__all__`, or the function body is on the `def` line. A `TYPE_CHECKING` move also needs the
annotations to be postponed or quoted: otherwise Python 3.12 and 3.13 raise `NameError`
when the function is defined, so unskein postpones them itself, unless the module imports
a library that reads annotations at run time (pydantic, fastapi, typer, msgspec, attrs,
sqlalchemy and similar) or mentions `get_type_hints`, `singledispatch` or `__annotations__`
("may read its annotations at run time"). Comments, line endings (CRLF), a BOM and the
declared encoding survive the edit.

`--run` goes one step further and imports every module of the tangles, before and after the
cuts, each one in its own isolated subprocess (`python -I -B`, 60 seconds at most). A module
that imported before and does not import after is a regression; it marks the cut whose
edited file appears in the traceback as "Broken". **`--run` executes code of the analyzed
project** (the module-level code of the modules it imports), always on the temporary copy,
which for `--run` holds the whole project tree (without `.git`, virtual environments and
caches) so data files read at import exist. Modules that do not import even before the cuts
(missing dependencies, data or services) are counted and cannot show a regression; pick the
interpreter that has the project's dependencies with `--python PATH`.

What the proof does not see: code that reads the moved name by string or by module
(`eval`, `getattr(sys.modules[...])`, another module doing `m.dep`), code outside the
project that reassigns `pkg.X` after a bypass, a module object kept in another variable and
passed to `vars()`, libraries or frameworks elsewhere that read a module's annotations once
they are postponed (pydantic models, `functools.singledispatch`, `typing.get_type_hints`),
and a function that
only runs while the module loads through other functions (direct calls and instantiations
at import time are refused; chains of calls are not followed). `--run` catches the ones
that fail while importing; the others fail later, so run your tests. When a module stops
importing but no edited file is in the traceback, the summary counts it apart and the
cuts stay "Proven": read that line before trusting the table.

The proof never changes the exit code. It reads the import graph, not behavior: a proven
cut means the dependency is gone and, with `--run`, that the modules still load; it does not
run your tests.

On litellm (240 cuts), `--prove` takes about 17 seconds on top of the plan and proves 218
cuts (200 lazy, 14 by importing from the defining module, 4 by postponing annotations);
13 are named design smells (8 where a base class imports its subclass, 5 where a setting is
copied at import time) and 9 have other reasons (3 need design, 2 belong to modules that
read `__annotations__` or import pydantic, 1 reuses the name `litellm` in several import
statements, 1 reads a mutable name, 1 runs at import time, 1 cannot be rewritten as one
edit). Applying the proven cuts shrinks the main tangle from 616 to 123 modules and
leaves the bedrock tangle (9 modules) untouched. With `--run` and the interpreter that runs
unskein, all 625 modules of the tangles imported before and after, with no regressions; the
check took about 14 minutes (one subprocess per module, each importing litellm), so use it
when you can afford the wait.

## HTML pages: `html`

```bash
unskein scan services/api --no-ai -o reports/api-scan.md
unskein untangle services/api -o reports/api-untangle.md
unskein html reports
```

`unskein html [PATH]` turns the reports saved with `-o` into web pages: one page per `.md`
file directly inside the folder (default: the current folder), in file-name order, and an
`index.html` that lists them all. Open `index.html` in a browser.

- **Index**: a table with the general metrics of each `scan` report (modules, internal
  dependencies, cycles, tangles, warnings…), one row per report, then a link to every
  report, untangle plans included. The figures are copied from each report, not computed
  again; reports in different languages get their own columns.
- **Pages**: the report as it is, with its tables and lists, and links to the index and to
  the previous and next report. A wide table scrolls sideways inside the page.
- **Self-contained**: each page carries its own styles, loads nothing from the network and
  runs no script, so it can be opened offline, attached to an e-mail or kept as a CI
  artifact. Light or dark follows the system. Module names and paths are shown as text,
  never interpreted as HTML.

| Option | What it does |
|---|---|
| `PATH` | Folder with the saved reports (default: current folder). |
| `-o`, `--output DIR` | Folder to write the pages to (default: `PATH/html`). Existing pages are overwritten. |
| `--lang es\|en` | Language of the index and the links between pages. Each report keeps the language it was saved in. |

It renders the Markdown unskein writes; it is not a general Markdown converter. A report
named `index.md` is refused, because its page would replace the index. Running it again
gives the same files, byte for byte.

## Excluding paths

Three sources are combined; none replaces the others:

1. The `.gitignore` at the project root.
2. A `.unskeinignore` at the project root, same syntax, for code that is in
   git but should not be analyzed (generated code, vendored packages).
3. `--exclude` flags and `exclude` in `.unskein.toml`.

Test code (`tests/`, `test/`, `test_*.py`, `*_test.py`, `conftest.py`) is skipped
unless you pass `--include-tests`. One exception: a `*_test.py` file outside the test
directories that the rest of the code imports (`quellen_test.py`) is kept, since it is
production code with a test-like name. `test_*.py` files are always test code.

A pattern with a slash in the middle is anchored to the root:
`migrations/**` only skips the top-level folder, while `migrations/` or
`**/migrations/**` skip it at any depth.

## Configuration

unskein reads two files, both optional:

- **Project file**: `.unskein.toml` (with the leading dot) in the folder you
  **analyze**, not the folder you run the command from. `unskein scan ~/code/app`
  reads `~/code/app/.unskein.toml`.
- **User file**: `~/.config/unskein/config.toml`, used for every project you
  analyze. The place for your AI model when you scan projects that are not
  yours.

```bash
unskein init                # writes ./.unskein.toml
unskein init --user         # writes ~/.config/unskein/config.toml (creates the folder)
unskein init --force        # replaces an existing file
unskein config save         # checks ./.unskein.toml and saves it as the user file
```

`init` takes a folder (`PATH`, default: current folder), `--user`, `--force`
and `--lang` for its messages. It writes a file where every setting is commented out at its default,
with a line explaining it. Uncomment only what you want to change. It never
overwrites an existing file without `--force`.

`config save` takes a file (`SOURCE`, default: `./.unskein.toml`), `--force`
and `--lang`. It validates the file first, so a typo stops it before anything
is written, then copies it as it is, comments included, to
`~/.config/unskein/config.toml`, creating the folder if needed. It never
replaces an existing user file without `--force`. A usual path: `unskein init`
in any folder, edit the file, try it with `unskein scan`, then
`unskein config save`. If the file holds `[ai] api_key`, it is saved readable
only by you and you get a warning: prefer the `UNSKEIN_API_KEY` variable.

Precedence, highest first:

- **Most settings**: flag > environment variable > `.unskein.toml` > default.
  The only documented environment variable here is `UNSKEIN_LANG`.
- **AI model and secrets**: `UNSKEIN_AI_MODEL`, `UNSKEIN_API_KEY`,
  `UNSKEIN_AI_API_BASE` > `.unskein.toml` > `--api-key`.

The project's `.unskein.toml` wins over the user file key by key, and
excludes from both are added together. A typo or a wrong type in either file
stops the scan with exit code 1 and names the file and the key.

If your packages live somewhere other than the root or `src/`, set
`source_roots` in `[analysis]`.

A directory symlink that gives a package a second name (`src/admin_web ->
verwaltung/admin_web`, imported as `admin_web`) is followed back to the real package,
also on Windows checkouts where git writes the link as a small text file. For other
aliases, list them in `module_aliases` in `[analysis]`. At run time `admin_web` and
`verwaltung.admin_web` are two module objects; the graph merges them into one node,
because it describes the architecture, not the interpreter's module table.

The `[findings]` table tunes the findings; modules that are run from outside the
code can be listed in `entry_points` (scripts in `pyproject.toml` and `__main__`
modules are detected on their own). The `package_depth` setting changes how
packages are named.

To check your architecture's layers, list them from the highest to the lowest as
package prefixes:

```toml
[layers]
order = ["app.web", "app.services", "app.core"]
```

A module belongs to the layer with the longest matching prefix; an import from a lower
layer into a higher one is reported as a layer violation. Modules in no layer are not
checked, and without `[layers]` there is no layer rule.

To declare which modules are public API and which are internal, use `[api]` (see "API leaks
and `--api-leaks`"): `public` and `internal` are lists of module prefixes and the longest
matching prefix decides.

## AI interpretation

The AI step is optional and goes through LiteLLM, so it works with a local
model, a cloud provider or a LiteLLM Proxy. Three settings drive it:

| Setting | Environment variable | `.unskein.toml` | What it is |
|---|---|---|---|
| Model | `UNSKEIN_AI_MODEL` | `[ai] model` | `provider/model`, as LiteLLM names it. Without it, no AI. |
| API key | `UNSKEIN_API_KEY` | `[ai] api_key` | Optional: if unset, LiteLLM reads the provider's own variable (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`...). |
| Endpoint | `UNSKEIN_AI_API_BASE` | `[ai] api_base` | Only for local servers, Azure and proxies. |

Environment variables win over `.unskein.toml`. Keep keys in environment
variables: a key written in `.unskein.toml` can end up in git.

unskein reads environment variables, not `.env` files. To use one, load it
in your shell first (`set -a; source .env; set +a`) or with a tool such as
direnv. `.env.example` in the repository lists the variables.

### Providers

| Provider | `model` | Key and endpoint |
|---|---|---|
| Ollama (local) | `ollama/qwen2.5-coder:7b` | `api_base` `http://localhost:11434`; no key |
| OpenAI | `openai/<model>` | `OPENAI_API_KEY` |
| Claude (Anthropic) | `anthropic/<model>` | `ANTHROPIC_API_KEY` |
| Gemini | `gemini/<model>` | `GEMINI_API_KEY` |
| Azure OpenAI | `azure/<deployment>` | `AZURE_API_KEY`, `AZURE_API_VERSION`, and `api_base` (your resource URL) |
| AWS Bedrock | `bedrock/<model id>` | `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_REGION_NAME` |
| Mistral | `mistral/<model>` | `MISTRAL_API_KEY` |
| Groq | `groq/<model>` | `GROQ_API_KEY` |
| DeepSeek | `deepseek/<model>` | `DEEPSEEK_API_KEY` |
| LiteLLM Proxy | `litellm_proxy/<alias>` | `api_base` (the proxy URL) and your virtual key |
| OpenAI-compatible server (LM Studio, vLLM) | `openai/<model>` | `api_base` (e.g. `http://localhost:1234/v1`); any non-empty key (e.g. `sk-local`) if the server checks none |

Replace `<model>` with a current model of the provider; the LiteLLM
documentation lists the names. `UNSKEIN_API_KEY` can replace any of the keys
above, except the AWS credentials. Some examples:

```bash
# Claude
export UNSKEIN_AI_MODEL="anthropic/<model>"
export ANTHROPIC_API_KEY="sk-ant-..."

# Azure OpenAI
export UNSKEIN_AI_MODEL="azure/my-deployment"
export UNSKEIN_AI_API_BASE="https://my-resource.openai.azure.com"
export AZURE_API_KEY="..."
export AZURE_API_VERSION="2024-10-21"

# LiteLLM Proxy
export UNSKEIN_AI_MODEL="litellm_proxy/my-alias"
export UNSKEIN_AI_API_BASE="https://litellm.example.com"
export UNSKEIN_API_KEY="sk-..."
```

Or, for a model without a secret, in `.unskein.toml`:

```toml
[ai]
model = "ollama/qwen2.5-coder:7b"
api_base = "http://localhost:11434"
```

Reasoning models only accept temperature 1, and unskein picks it from what
LiteLLM knows about the model. A proxy alias can be any name, so for
`litellm_proxy/` models unskein first asks the proxy (`/model/info`, with the
same key) whether the alias is a reasoning model.

To check the setup, run `unskein scan . --verbose`: a line with the tokens
used means the model answered. If the report has no AI section, it says why.

What leaves your machine: module names and their metrics (coupling, cycles,
tangles). Never source code. With `--no-ai` or a local model, nothing does.
unskein has no telemetry of any kind.

If the model fails, times out (60 s for direct calls; behind a proxy, the
proxy decides) or answers in the wrong format, the report is still produced
without the AI section and says why. The answer comes in the report language.

## Exit codes

| Code | Meaning |
|---|---|
| `0` | Analysis done, no `high` severity problem. |
| `1` | Usage error: bad path, no `.py` files, invalid config, existing file in `init`, no reports for `html`. |
| `2` | Analysis done and the AI flagged a `high` severity problem. |
| `3` | Internal error (a bug): the full traceback is shown. Please report it. |

`--min-severity` only filters what is shown; it does not change the exit code.

## Performance

From 500 files, parsing runs in parallel with up to 8 processes (tune
`parallel_threshold` and `max_workers` in `.unskein.toml`). Files of 5 MB or more
are skipped with a warning, and in parallel parsing a file that takes more
than 30 s is skipped too. `--verbose` prints the duration and the peak memory
of the run, measured locally and never sent anywhere. `--star-fixes` adds work
(15 to 20 % on a project of 2,900 modules) and is off by default; `--api-leaks` adds about
2 % (0.05 s) and is off by default too.

## Troubleshooting

- **"No .py files found"**: check the path, and that `.gitignore`,
  `.unskeinignore` or `--exclude` are not excluding everything. Tests are
  skipped by default.
- **Imports reported as unresolved**: your packages may live outside the root
  and `src/`; set `source_roots`.
- **No AI section**: no model is configured, or `--no-ai` was passed. The
  report says which.
- **"The model could not be reached (AuthenticationError)"**: the key is
  missing or wrong. Check `UNSKEIN_API_KEY` or the provider's variable.
- **"...(NotFoundError)" or "(BadRequestError)"**: the model name is wrong or
  the provider prefix is missing (`anthropic/`, `azure/`...). `--verbose`
  shows the provider's message.
- **"The model did not answer in time"**: try a faster model; for a large
  local model, a smaller one.
- **"The model's answer does not follow the expected format"**: common with
  small local models. Try again or use a larger model.
- **Wrong language**: pass `--lang`, or set `UNSKEIN_LANG` or
  `[general] lang`.
- **A bug**: open an issue at https://github.com/mapenzo/unskein/issues with
  the output of `--verbose`.
