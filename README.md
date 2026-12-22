<p align="center">
  <img src="https://raw.githubusercontent.com/mapenzo/unskein/main/docs/assets/banner.svg" alt="unskein: a tangled skein of threads straightening into ordered module lanes" width="100%">
</p>

<p align="center">
  <strong>See what ties your Python monolith together, and which import cuts undo it.</strong>
</p>

<p align="center">
  <img alt="Python 3.12+" src="https://img.shields.io/badge/python-3.12%20%7C%203.13%20%7C%203.14-3444A8">
  <img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-18877A">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-D69A1C">
  <img alt="Zero telemetry" src="https://img.shields.io/badge/telemetry-none-6A3F99">
</p>

---

Before you cut your Python monolith, see what binds it: your import cycles, which cuts
undo them, which of those cuts disappear when a copy is re-analyzed, and which leave the
modules importable under `--run`. Free, works offline, no telemetry. `--run` executes your
project's modules in isolated subprocesses; nothing in unskein runs your tests.

Every Python project starts as a few clean modules. A year later, `services` imports
`models`, `models` imports `utils`, `utils` quietly imports `services`, and changing one
file breaks three others you never touched.

**unskein** pulls that skein apart. Point it at a project and it maps every import between
your modules, measures how tightly each one is bound to the rest, finds the cycles, and
shows which cuts undo them.

```bash
unskein scan .
```

> [!NOTE]
> unskein is in **alpha** (v0.4.0). `unskein scan <path>` works end to end (graph,
> coupling, cycles, findings, optional AI interpretation, Markdown report in English or
> Spanish), and `unskein untangle <path>` plans how to undo the tangles. The first sample
> below shows the v0.1 report, AI section included; the `untangle --prove` sample is
> [further down](#untangling-a-real-project).

## What you get

```text
$ unskein scan ./shop

# Analysis of shop

## Summary
42 modules, 118 internal dependencies. 2 dependency cycles.
Architecture health: fair.

## Dependency cycles
1. shop.orders → shop.billing → shop.orders
2. shop.catalog → shop.search → shop.index → shop.catalog

## Most coupled modules (top 3 of 42)
| Module          | Ca | Ce | Instability |
|-----------------|----|----|-------------|
| shop.core.db    | 19 |  2 | 0.10        |
| shop.orders     |  8 |  9 | 0.53        |
| shop.api.routes |  0 | 14 | 1.00        |

## Problems flagged (AI)
[high] orders and billing depend on each other
  Any change to invoice logic forces a change in order handling, and vice versa.
  Recommendation: move the shared Invoice type into its own module both can import.
```

- **Dependency graph**: every import between your own modules, with third-party
  packages kept out of the way.
- **Coupling metrics**: afferent (Ca), efferent (Ce) and instability for each module,
  so you can tell a stable core from a fragile hub.
- **Architecture findings**: unstable dependencies, bottlenecks, growing orchestrators
  and orphan modules, each with a recommendation. Computed from the graph, so they
  appear also without AI.
  An optional layer check (`[layers]` in `.unskein.toml`) reports imports that go up the
  layers you declare.
- **Package overview and impact**: coupling measured between packages, and for each
  coupled module how many others depend on it, directly or indirectly.
- **Monorepo distributions**: with no configuration, each `pyproject.toml` or `setup.cfg`
  is a distribution, and unskein says whether each one can be installed alone. Imports
  inside a `try` that catches import errors (without re-raising) count as optional, so they
  are not reported.
  It also reports dependencies declared only in an extra but imported at load time,
  imports of code no distribution ships, and cycles between distributions, with the
  status of each edge. Each finding has a fix you can copy, such as
  `add "litellm>=1.105.0" to [project] dependencies in enterprise/pyproject.toml`.
  Against deptry and tach on litellm, this replaces hundreds of per-import lines with one
  finding per pair of distributions and drops their false positives on guarded imports.
- **Imports that break in production**: an import of a project module that does not
  exist, from packaged code, at load time or in a function and unguarded. Imports under
  `TYPE_CHECKING`, guarded ones and test imports are kept apart. pylint and mypy also find
  the broken import, but they need the environment installed and do not tell these uses
  apart. unskein needs no environment, and its fix comes from the code: it names the
  module that defines the symbol, or says that none does. On litellm it found two such
  imports, one of them to a module deleted in a refactor.
- **Native boundary**: compiled extensions (`.so`, `.pyd`, Cython `.pyx`, maturin
  `module-name`) and stub-only modules (`.pyi`) are nodes with their exact Ca and an
  unknown Ce, since what compiled code imports cannot be read. A section lists, for each
  one, what proves it exists, how packaged code uses it and whether it works without it,
  and a finding flags an extension the code guards in one place (expecting it can be
  missing) but imports unguarded elsewhere. On litellm, grimp and pydeps do not see its
  Rust extension at all; tach sees it only once it is named in its configuration, and
  neither tach nor mypy tells the guarded import apart from the five that would raise
  `ImportError` without the extension.
- **API leaks** (opt in with `--api-leaks`): code outside a package that imports what the
  package keeps internal — a `_private` module or one you declare internal in `[api]` — or
  goes around a facade that already offers the name. One finding per module, with the import
  to write instead when unskein can prove it safe and the reason when it cannot. On litellm
  it finds 6 internal modules (77 statements) and 14 bypassed facades (25 statements), proves
  a fix for 26 of 102 statements and explains the other 76 (5 would be unsafe import cycles);
  applying the fixes leaves each of the 2,642 modules that can be imported there importing
  exactly as before (the other 183 fail for missing dependencies before and after).
  ruff's `import-private-name` gives 2,547 findings on the same checkout, 2,477 of them inside
  `litellm` itself, and no fix. It adds about 2 % to a scan and is off by default.
- **Star imports** (opt in with `--star-fixes`): one finding per module imported with
  `from x import *` outside a package facade. For each statement it gives the explicit
  import to write when it can prove it safe, and says why otherwise. Without the option,
  star imports are only listed as warnings and the scan costs nothing extra. On litellm it
  fixes 64 of 74 statements and explains the other 10 (7 import cycles, 3 names that may be
  unbound); applying the fixes leaves every one of its 2663 modules importing exactly as
  before, while removestar's rewrite of the same files makes `import litellm` fail (a name
  another module imports through a star was dropped), along with 1515 other modules. The
  option rereads the modules involved: 15 to 20 % more time on a project of 2,900
  modules.
- **Untangle plan** (`unskein untangle`): for each tangle, the imports to cut, the
  cheapest refactoring step for each (with file, line and symbols) and a before/after
  simulation. import-linter (through grimp) can nominate a minimal set of imports whose
  removal breaks the cycles, and the commercial tools that plan cuts (Sonargraph,
  Structure101, Lattix) target Java/.NET. unskein goes on to pick a concrete Python step for
  each import. With `--prove` it applies the cuts to a temporary copy, re-analyzes it and
  marks a cut *proven* when the import is gone there (lazy imports, `TYPE_CHECKING`,
  postponed annotations, imports from the defining module); the rest say why they are not
  proven, or name the design smell behind them. Proven means the edge disappears when the
  copy is re-analyzed, not that your tests pass. On litellm, 218 of 240 cuts are proven,
  the main tangle shrinks from 616 to 123 modules, and with `--run` all 625 modules of the
  tangles still import afterwards (about 14 minutes). Outside litellm, fewer cuts are
  proven: see [below](#untangling-a-real-project). Your project is never modified.
- **Cycle detection**: import loops that make code hard to test and impossible to split.
  Only imports that run when the code is imported count; those inside functions or under
  `TYPE_CHECKING` are reported apart as hidden coupling.
  unskein supports Python 3.12 to 3.14. A file that uses Python 3.15's `lazy import` is a
  syntax error there: unskein skips it with a parse-error warning.
- **Re-exports resolved**: `from app import Engine` is traced through `__init__.py`
  facades to the module that actually defines `Engine`, so cycles hidden behind a
  package's `__init__.py` still show up. `import pkg as p` followed by `p.name` is
  traced the same way.
- **An AI reading of the numbers** (optional): a short summary and the problems worth
  fixing, in English or Spanish.

## Untangling a real project

`unskein untangle --prove` on [rich](https://github.com/Textualize/rich) (one tangle), with
no AI involved. Rows are trimmed; the full run lists all 29 cuts:

```text
$ unskein untangle ./rich --prove

Tangles: 1 · imports to cut: 29 · total cost: 95.
Simulation after the cuts: tangles 1 → 0, cycles 100+ → 0.

Proof: 5 of 29 cuts proven, 24 not proven, 0 broken. After applying them: tangles 1, cycles 100+.

 Import                 Step                  Cost  Evidence                    Proof
 rich.console →         Postpone annotations  2     rich/console.py:44 ·        Proven
 rich.emoji                                         EmojiVariant
 rich.palette →         Lazy import           3     rich/palette.py:78 ·        Not proven: the import is
 rich.color                                         Color                       not at module level
 rich.box →             Move the symbol       4     rich/box.py:425 ·           Not proven: needs design
 rich.columns                                       Columns
 …
```

Read it as a plan to review. The cuts are a heuristic (not guaranteed minimal), the
simulation is optimistic, and a *proven* cut only means its import disappears when a copy
is re-analyzed: on rich, the 5 proven cuts leave the tangle in place.

| Project | Cuts proven | Command |
|---|---|---|
| litellm `a93c396a5c` | 218 of 240 (tangle 616 → 123 modules) | `unskein untangle . --prove` |
| rich `9d8f9a3` | 5 of 29 | `unskein untangle . --prove` |
| networkx `a325f6a` | 7 of 32 | `unskein untangle . --prove` |
| aiohttp `a2c6c92` | 0 of 1 | `unskein untangle . --prove` |

Measured by the author with unskein `d8668a6`, run from the root of each checkout (see
[`docs/prove-outside-litellm.md`](docs/prove-outside-litellm.md)).
litellm is the project the feature was developed against.

## How it works

```mermaid
flowchart LR
    A[Find .py files] --> B[Parse imports<br/>with ast]
    B --> C[Resolve<br/>re-exports]
    C --> D[Build graph<br/>and metrics]
    D --> E[AI interpretation<br/>optional]
    D --> F[Report]
    E --> F
```

The graph and the metrics are **deterministic**: they are always computed from your
code, without an LLM. The AI only interprets numbers the graph has already produced.
It never decides what counts as a module or an import. If the AI step is not configured
or fails, you still get the full report.

unskein does not run your code: it reads it with Python's own `ast` parser. The only
exception is `unskein untangle --prove --run`, which you ask for explicitly and which
imports the project's modules in isolated subprocesses, on a temporary copy.

## Quickstart

```bash
pip install unskein
unskein scan path/to/project
```

No config file is needed. To tune settings, `unskein init` writes a `.unskein.toml` in
the current folder with every option commented out at its default (`--user` writes
`~/.config/unskein/config.toml` instead). A project's `.unskein.toml` is read from the
folder you analyze; the user file applies to every project. Once a `.unskein.toml` works
for you, `unskein config save` validates it and saves it as your user file.

`unskein guide` shows the full usage guide of the installed version, in English or
Spanish (`--lang es`).

Common options:

```bash
unskein scan . --no-ai                         # metrics only, no LLM call
unskein scan . --exclude "migrations/"        # skip paths (repeatable)
unskein scan . --min-severity medium           # hide low-severity findings
unskein scan . -o report.md                    # also save the report as Markdown
unskein html reports/                          # saved reports as HTML pages with an index
unskein scan . --lang es                       # informe en español
unskein scan . --star-fixes                    # the explicit import for each `from x import *`
unskein scan . --api-leaks                     # imports that reach into what a package keeps internal
```

`unskein html` reads a folder of reports saved with `-o` and writes one self-contained
HTML page per report plus an `index.html` with the general metrics of each `scan` side by
side. The pages load nothing from the network and run no script, so they work offline, as
an e-mail attachment or as a CI artifact.

Paths in `.gitignore` are skipped automatically. To exclude code that *is* tracked in
git, such as generated files, list it in a `.unskeinignore` file with the same syntax.

Test code (`tests/`, `test_*.py`, `*_test.py`, `conftest.py`) is left out by default,
since tests import almost everything and would drown out the real architecture. A
`*_test.py` file that the rest of the code imports is kept as a module. Pass
`--include-tests` to analyze it too. Projects using a `src/` layout are detected
automatically; for other layouts, set `source_roots` in `.unskein.toml`.

### Exit codes

| Code | Meaning |
|---|---|
| `0` | Analysis finished with no high-severity problems (`--min-severity` only filters what is shown) |
| `1` | Usage error: bad path, no `.py` files, invalid config |
| `2` | Analysis finished and found high-severity problems |
| `3` | Internal error (a bug; the traceback is shown) |

## Bring your own model

The AI step goes through [LiteLLM](https://docs.litellm.ai/), so any provider it
supports works, including a free local model with [Ollama](https://ollama.com/):

```bash
export UNSKEIN_AI_MODEL="ollama/qwen2.5-coder:7b"
export UNSKEIN_AI_API_BASE="http://localhost:11434"
unskein scan .
```

For a cloud model, name it `provider/model` and give its key. The provider's own
variable works, or `UNSKEIN_API_KEY`:

```bash
export UNSKEIN_AI_MODEL="anthropic/<model>"
export ANTHROPIC_API_KEY="sk-ant-..."
```

Behind a team [LiteLLM Proxy](https://docs.litellm.ai/docs/simple_proxy)? Use the
`litellm_proxy/` prefix and your virtual key. unskein asks the proxy whether the alias
is a reasoning model, so any alias name works:

```bash
export UNSKEIN_AI_MODEL="litellm_proxy/my-alias"
export UNSKEIN_AI_API_BASE="https://litellm.example.com"
export UNSKEIN_API_KEY="sk-..."
```

`unskein guide` has a recipe for each provider: OpenAI, Claude, Gemini, Azure OpenAI,
AWS Bedrock, Mistral, Groq, DeepSeek, LiteLLM Proxy and OpenAI-compatible local
servers. Direct calls are limited to 60 s; through a proxy the proxy decides. If the
AI call fails for any reason, the report is still produced, with a notice.

Settings are read in this order, first match wins:

1. Environment variables: `UNSKEIN_AI_MODEL`, `UNSKEIN_API_KEY`, `UNSKEIN_AI_API_BASE`
2. `.unskein.toml` in the analyzed folder, or `~/.config/unskein/config.toml` for every
   project (`unskein init --user` creates it, `unskein config save` fills it from a
   `.unskein.toml`)
3. The `--api-key` flag, for quick tests only, since it ends up in your shell history

Templates: [`.env.example`](.env.example) (unskein reads environment variables, not
`.env` files: load it in your shell first) and `unskein init` for a commented
`.unskein.toml`.

## Privacy

**No telemetry. None.** unskein does not collect usage data, not even anonymously.
The only network request it makes is the LLM call you configure yourself, and there
is none with `--no-ai` or a local Ollama model. With a cloud model, what leaves your
machine is module names and coupling metrics (counts, cycles, tangles), never source
code or file paths. unskein also stops LiteLLM from downloading its price map or
sending telemetry. The timing and memory stats shown with `--verbose` are computed
on your machine and stay there. API keys never appear in logs or reports.

## Roadmap

| Status | Scope |
|---|---|
| **Available** | Python: module-level graph, coupling metrics, import-time cycles and hidden coupling, architecture findings and layer checks, package overview and impact, untangle plan, Markdown report in English or Spanish, HTML pages of saved reports, optional AI interpretation |
| **Coming soon** | Support for other languages |
| Also planned | Code suggestions in AI recommendations, JSON output |
| Later | CVE analysis and a full architecture map |

## Contributing

Issues and pull requests are welcome, in English or Spanish. Start with
[CONTRIBUTING.md](CONTRIBUTING.md) and [docs/architecture.md](docs/architecture.md).

```bash
uv sync
uv run pytest --cov
```

## License

[MIT](LICENSE). The name comes from *unskein*: to unwind a skein of yarn.
