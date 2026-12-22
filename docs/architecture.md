# Arquitectura de unskein (v0.1)

Este documento recoge el diseño técnico completo acordado para v0.1, capa por
capa, en el orden en que se ejecuta el pipeline. Es la referencia de diseño
antes de escribir código — si algo del código diverge de aquí, o se actualiza
este documento, o se discute el cambio explícitamente.

Pipeline general:

```
discovery → parse → resolve_indirection → analyze (grafo + métricas) → IA (opcional) → report
```

---

## 1. El adapter (`parsers/base.py`, `parsers/models.py`)

Contrato común para que cualquier lenguaje (Python en v0.1, TS/Java después)
se integre al pipeline sin reescribirlo. Los datos (`ImportEdge`,
`ModuleInfo`, `ReExport`, `ParseResult`) viven en `parsers/models.py`, sin
dependencias; `parsers/base.py` solo contiene `LanguageAdapter`. Así
`indirection.py` depende de `models` y `base` de ambos, sin ciclo (antes
`base` ↔ `indirection` se importaban mutuamente — unskein lo detectaba en
su propio código).

```python
# parsers/models.py
from dataclasses import dataclass, field
from pathlib import Path

@dataclass
class ImportEdge:
    source: str
    target: str
    is_external: bool
    symbol_name: str | None = None   # None si es import de módulo completo
    line_number: int | None = None
    kind: ImportKind = ImportKind.MODULE   # dónde está la sentencia (MODULE, LAZY, TYPE_CHECKING)

@dataclass
class ModuleInfo:
    name: str
    file_path: Path
    imports: list[ImportEdge] = field(default_factory=list)

@dataclass
class ReExport:
    exporting_module: str
    original_module: str
    symbol_name: str

@dataclass
class ParseResult:
    modules: list[ModuleInfo]
    language: str
    re_exports: list[ReExport] = field(default_factory=list)
    warnings: list[ParseWarning] = field(default_factory=list)

class WarningCode(StrEnum):
    STAR_IMPORT, RELATIVE_BEYOND_TOP, UNRESOLVED_IMPORT, FILE_TOO_LARGE,
    PARSE_ERROR, PARSE_TIMEOUT, REEXPORT_CYCLE, REEXPORT_DEPTH_EXCEEDED

@dataclass(frozen=True, slots=True)
class ParseWarning:
    code: WarningCode
    path: Path | None   # None en problemas de proyecto (ciclos de re-export)
    line: int | None
    detail: str         # dato técnico neutro de idioma, nunca una frase traducida

# parsers/base.py
class LanguageAdapter(ABC):
    @property
    @abstractmethod
    def language_name(self) -> str: ...

    @property
    @abstractmethod
    def file_extensions(self) -> list[str]: ...

    @abstractmethod
    def discover_files(self, root: Path, exclude: list[str]) -> list[Path]: ...

    @abstractmethod
    def plan_parse(self, files: list[Path], root: Path) -> ParsePlan: ...
    # ParsePlan(tasks=[(path, nombre)], shared=...): las tareas en el orden en que
    # se combinan los resultados, y lo que todas comparten (el índice de módulos).

    @abstractmethod
    def parse_task(self, task: ParseTask, shared: Any) -> FileParseResult: ...
    # Pura y serializable: es la unidad de trabajo de un worker.

    def parse(self, files: list[Path], root: Path) -> ParseResult:
        """Secuencial, construido sobre plan_parse + parse_task (un solo camino)."""

    @abstractmethod
    def normalize_module_name(self, file_path: Path, root: Path) -> str: ...

    def resolve_indirection(self, result: ParseResult) -> ParseResult:
        """Implementación default, compartida entre lenguajes (ver sección 2)."""
        ...
```

Decisiones clave:
- `is_external` vive en el propio `ImportEdge`, calculado por cada adapter
  comparando el primer segmento del import contra los módulos del proyecto
  (no contra una lista de stdlib/paquetes conocidos — más robusto).
- `ParseResult.warnings` en vez de excepciones duras: un archivo con sintaxis
  inválida no debe tumbar el análisis completo del proyecto.
- Los warnings son **estructurados** (`ParseWarning`: `code` + `path` +
  `line` + `detail`), no strings: el reporte los traduce a ES/EN a partir del
  `code` y los agrupa por tipo (un proyecto con 264 star imports muestra una
  línea, no 264). `detail` solo lleva datos neutros de idioma (nombres de
  módulo, tamaños, texto de la excepción). `frozen` → hashables, así la
  deduplicación de `resolve_indirection` sigue funcionando.
- `resolve_indirection` tiene implementación default en la clase base porque
  la lógica de "seguir la cadena de re-exports" es un problema de grafos, igual
  en cualquier lenguaje. Lo que cambia por lenguaje es cómo se *detecta* un
  re-export (eso sí vive en `parse()`).

---

## 2. Resolución de indirección (re-exports)

Objetivo: reescribir `ImportEdge.target` cuando apunta a un módulo "fachada"
(que solo re-exporta), para que apunte al módulo real donde vive el símbolo.
Necesario desde v0.1 — sin esto, ciclos reales de acoplamiento quedan
invisibles cuando pasan por un `__init__.py` que re-exporta.

```python
MAX_RESOLUTION_DEPTH = 10

ReExportIndex = dict[tuple[str, str], str]  # (módulo_exportador, símbolo) -> módulo_original

def build_reexport_index(re_exports: list[ReExport]) -> ReExportIndex:
    index: ReExportIndex = {}
    for re_export in re_exports:  # orden de código: el primero gana
        index.setdefault((re_export.exporting_module, re_export.symbol_name), re_export.original_module)
    return index

def resolve_target(
    module: str, symbol: str | None, index: ReExportIndex, path: list[str] | None = None,
) -> tuple[str, list[str]]:
    if path is None:
        path = []

    if symbol is None or (module, symbol) not in index:
        return module, []
    if module in path:
        members = ", ".join(sorted(path[path.index(module):]))
        detail = f"{symbol}: {members}"
        return module, [ParseWarning(WarningCode.REEXPORT_CYCLE, None, None, detail)]
    if len(path) >= MAX_RESOLUTION_DEPTH:
        detail = f"{symbol}: {module}"
        return module, [ParseWarning(WarningCode.REEXPORT_DEPTH_EXCEEDED, None, None, detail)]

    path.append(module)
    return resolve_target(index[(module, symbol)], symbol, index, path)
```

`resolve_indirection(result) -> ParseResult` aplica `resolve_target` a cada
arista **interna con símbolo** y devuelve un `ParseResult` nuevo (función
pura, no muta la entrada):
- Externos e imports de módulo completo (`symbol_name is None`) quedan igual.
- Las aristas de la propia fachada también se resuelven (`app/__init__` →
  módulo que define el símbolo): la fachada depende realmente de él.
- Si la resolución termina en el propio módulo origen, la arista se descarta
  (igual que los auto-imports en el parser).
- Warnings deduplicados y añadidos tras los del parser. El warning de ciclo
  es **canónico**: nombra el símbolo y los miembros del ciclo ordenados (se
  guarda el camino como `list`, no `set`, para saber dónde empieza el ciclo),
  así cualquier punto de entrada al mismo ciclo produce el mismo texto → un
  único warning por ciclo.

Decisiones:
- Ciclos de re-export no rompen el análisis, degradan con warning (misma
  filosofía que archivos no parseables).
- Externos (`is_external=True`) nunca se resuelven — no tiene sentido seguir
  la cadena dentro del código de una librería.
- Resolución recursiva simple en v0.1, sin memoización — optimizar solo si el
  perfilado en proyectos grandes muestra que es necesario.

**Accesos por atributo.** Un `import pkg as p`, `import pkg` o `from pkg import sub`
(con `sub` paquete) liga un nombre a una fachada. En los módulos que importan algún
paquete, el parser recorre el árbol (`parsers/usage.py`, `collect_name_usage`) y guarda en
la arista las cadenas de atributos leídas a través del nombre (`ImportEdge.accessed`,
ordenadas) y si el nombre se usa suelto, se reasigna o se escribe a través de él (`p.x = ...`,
`del p.x`) (`ImportEdge.escapes`). Los bindings se cuentan por objeto (`Binding.refers_to`):
`import a` e `import a.b` ligan el mismo `a` y se analizan juntos; un nombre ligado a dos
objetos distintos (`import a` y `from x import a`) no se analiza. `import a.b` liga `a` con el
prefijo `b`: cada cadena va al import con el prefijo más largo (`a.b.c.f` leída por `a` es
`c.f` de la arista `a.b`; `_split_chains`), y una cadena igual al prefijo cuenta como uso
suelto de ese paquete. El recorrido usa una pila explícita, no `ast.NodeVisitor`, por coste.
`resolve_indirection` expande la arista (`expand_package_access`):
cada cadena baja por el prefijo más largo que sean submódulos del proyecto y el atributo
siguiente se sigue por los re-exports hasta el módulo que lo define
(`resolve_access`). Una arista por módulo destino, con el `kind` de la sentencia; si el
destino es el propio módulo, no hay arista. Conservador: con `escapes`, sin ningún
atributo leído o sin resolución, se mantiene la arista a la fachada. Fuera de alcance:
sombreado del nombre por parámetros o variables locales, definiciones `def`/`class` que
reutilicen el nombre, `__getattr__` dinámico y el `__all__` propio de la fachada (no se
consulta en el acceso por atributo; el `__all__` literal de la fuente de un star sí).

---

## 2.5. Discovery de archivos: excludes, symlinks, encoding

Cambios acordados tras revisar el escenario en detalle — afectan a
`discover_files` de cualquier `LanguageAdapter`, no solo Python.

### Excludes combinados de tres orígenes

```python
def load_exclude_spec(root: Path, cli_exclude: list[str]) -> pathspec.PathSpec:
    patterns = []
    if (root / ".gitignore").exists():
        patterns += (root / ".gitignore").read_text().splitlines()
    if (root / ".unskeinignore").exists():
        patterns += (root / ".unskeinignore").read_text().splitlines()
    patterns += cli_exclude
    return pathspec.PathSpec.from_lines("gitwildmatch", patterns)
```

`.gitignore` + `.unskeinignore` (nuevo) + `--exclude` se **combinan** (unión
de patrones), ninguno pisa a otro. `.unskeinignore` cubre el caso de código
versionado en git que se quiere excluir solo del análisis (ej. código
generado que sí vive en el repo).

### Symlinks: no seguir por defecto

`Path.rglob()` sigue symlinks siempre en Python 3.12 (el parámetro para
desactivarlo no existe hasta 3.13, y el mínimo del proyecto es 3.12) — por
eso el discovery usa `os.walk` en su lugar, con control explícito:

```python
def discover_files(
    root: Path, exclude_spec: pathspec.PathSpec, follow_symlinks: bool = False,
) -> Iterator[Path]:
    visited_directories: set[Hashable] = set()
    for dirpath, dirnames, filenames in os.walk(root, followlinks=follow_symlinks):
        if follow_symlinks:
            identity = _directory_identity(dirpath)  # (st_dev, st_ino)
            if identity in visited_directories:
                dirnames.clear()  # ya visitado por otra ruta simbólica — corta el descenso
                continue
            visited_directories.add(identity)
        for fname in filenames:
            if fname.endswith(".py"):
                rel_path = Path(dirpath, fname).relative_to(root)
                if not exclude_spec.match_file(str(rel_path)):
                    yield Path(dirpath, fname)
```

Dos riesgos distintos que esto evita:
- **Bucle infinito:** un symlink que apunta a un ancestro suyo (directo o en
  cadena) crea un ciclo de recorrido sin fin.
- **Fuga de alcance:** un symlink que apunta fuera del proyecto (otro repo, un
  venv compartido) haría que se analice código que el usuario no consideraba
  parte de "su proyecto".

### Poda de directorios excluidos

`walk_files` recibe las extensiones que se buscan: Python pide `.py` más las pruebas de
módulos sin `.py` (`.pyi`, `.so`, `.pyd`, `.pyx`), en un solo recorrido.

`walk_files` no entra en los directorios que el spec de excludes ya descarta
(`.venv/`, `build/`, `tests/`…): antes de iterar los archivos de cada directorio
quita de `dirnames` los subdirectorios cuya ruta relativa + `/` casa con el spec. Así
el coste del descubrimiento depende del contenido **analizado**, no del ignorado (un
`.venv/` con miles de archivos pasaba de ~300 ms a una fracción).

Semántica de git para las negaciones: un directorio excluido nunca se re-incluye,
así que con `build/` y `!build/keep.py`, `build/keep.py` **no** se analiza. Los
patrones que solo afectan a archivos no podan nada; los archivos se siguen filtrando
uno a uno.

**Default: `follow_symlinks=False`** — opción segura, sin fuga de alcance ni
riesgo de ciclo. `--follow-symlinks` la activa explícitamente para quien
tenga symlinks legítimos dentro de su propio proyecto (monorepos con paquetes
compartidos). La detección de ciclos por directorio real visitado es defensa en
profundidad y **solo corre con `--follow-symlinks`**: sin seguir symlinks los
bucles son imposibles y se ahorra una llamada por directorio (con `resolve()`, ~120
de los ~265 ms de Django). Se identifica el directorio por `(st_dev, st_ino)` de
`os.stat` (que sigue el enlace, como `resolve`, pero más barato); si el sistema de
archivos no da inodos (`st_ino == 0`), cae a la ruta resuelta para que todos los
directorios no parezcan el mismo.

### Detección de encoding por archivo

```python
import tokenize

def detect_encoding(file_path: Path, config_default: str | None) -> str:
    try:
        with open(file_path, "rb") as f:
            encoding, _ = tokenize.detect_encoding(f.readline)
        return encoding
    except SyntaxError:
        return config_default or "utf-8"
```

`tokenize.detect_encoding` es stdlib y ya implementa PEP 263 (encoding cookie
`# -*- coding: ... -*-`) y detección de BOM — no hace falta reinventar el
parser de la cookie. `--encoding` / `.unskein.toml` (`[analysis]
default_encoding`) es solo el *fallback* para cuando el archivo no declara
cookie y la detección automática falla — nunca fuerza un encoding sobre un
archivo que ya lo declara explícitamente.

## 2.6. Layout del proyecto (`parsers/layout.py`)

Un monorepo tiene varias distribuciones, y cada archivo debe nombrarse como lo
importa Python según la que lo empaqueta. `ProjectLayout` se calcula una vez dentro
de `plan_parse` y solo se usa ahí (`build_layout` + `name_files`); el `ParsePlan` que llega
a los workers lleva las tareas ya nombradas, el `ProjectIndex` compartido (con los archivos
no empaquetados), los warnings y los entry points. Sin configuración.

**Detección.** Una distribución es un directorio con `pyproject.toml`, `setup.py` o
`setup.cfg`; la raíz del proyecto lo es siempre, aunque no tenga manifiesto. Los
manifiestos se buscan en los directorios que el recorrido de discovery ya alcanzó (con
sus excludes y su política de symlinks): no hay un segundo `os.walk`. `setup.py` nunca
se ejecuta, solo marca la distribución.

**Raíz de import**: `src/` si existe y no es paquete, o el override del backend
(`[tool.uv.build-backend] module-root`, donde `""` es la raíz de la distribución,
`[tool.maturin] python-source`, `[tool.setuptools] package-dir`, `package_dir` de
`setup.cfg`).

**Paquetes que empaqueta**, por precedencia: (1) los declarados (`module-name` de uv y
maturin, `packages` de hatch, poetry y setuptools, `[options] packages` de
`setup.cfg`); (2) lo que empaqueta el backend cuando no declara nada, que depende de él: con
setuptools (`build-backend` que empieza por `setuptools`; o sin `[build-system]` ni
tabla de uv, maturin, hatch o poetry que declare raíz o paquetes; o solo `setup.py` /
`setup.cfg`) rige el autodescubrimiento: el directorio con el nombre normalizado de la
distribución (`litellm-enterprise` → `litellm_enterprise`) **más** todo paquete regular;
con cualquier otro backend, solo el del nombre normalizado y, si no existe, todo
subdirectorio de la raíz de import que sea identificador y tenga `__init__.py`. Si nada
de eso encuentra paquetes, o la raíz no tiene manifiesto, la distribución empaqueta todo
lo que contiene (el nombrado de siempre).

**Nombrado** (`ProjectLayout.name_of`): lo nombra la distribución más profunda cuyo
`import_root` contiene el archivo y cuyo primer segmento está en `packages`
(`is_packaged=True`). Si ninguna lo empaqueta, el nombre es relativo a la raíz del
proyecto (`is_packaged=False`); si algún segmento no es identificador (`.circleci`,
`e2e-stack`), se nombra por ruta POSIX, que contiene `/` y por tanto nunca coincide con
un import. `__init__.py` colapsa al paquete.

**Colisiones** (`name_files`): con el mismo nombre con punto gana el archivo nombrado por la
raíz de import más profunda (uno que ninguna distribución empaqueta pierde ante cualquiera);
el empate se resuelve por ruta, la menor en orden alfabético. Los demás se nombran por ruta y se emite `MODULE_NAME_COLLISION`. Manifiesto ilegible
(`MANIFEST_UNREADABLE`, usa la heurística) y paquete declarado inexistente
(`DECLARED_PACKAGE_MISSING`, se ignora esa entrada) también son warnings: el análisis
nunca se aborta por un manifiesto del usuario.

**`source_roots`** configurado desactiva la detección: un `Distribution` por raíz
configurada más la raíz del proyecto, cada uno empaqueta todo lo que contiene.

`ProjectIndex.from_names` construye `top_level` solo con nombres importables (sin `/`),
así que los imports entre miembros del workspace son internos. Los entry points se leen
de los scripts de todas las distribuciones, no solo de la raíz.

**Dependencias declaradas** (`parsers/requirements.py`, `read_dependencies`). Una
distribución cuyo manifiesto declara nombre (`[project] name`, `[tool.poetry] name` o
`[metadata] name` de `setup.cfg`) lleva un `DistributionInfo`: nombre normalizado PEP 503,
raíz, `requires`, `optional` y `groups` (tuplas ordenadas de pares extra o grupo →
nombres, inmutables y serializables; los grupos no declaran dependencias), versión literal, manifiesto y `ManifestStyle` (dónde se declaran las
requeridas, que decide la sintaxis del arreglo). Gana `pyproject.toml` con tabla `[project]`
(`dependencies`, `[project.optional-dependencies]`, `[dependency-groups]` de PEP 735 con
`include-group`); después `[tool.poetry]` (`dependencies` sin `python` ni las marcadas
`optional = true`, `extras`, `group.<g>.dependencies` y `dev-dependencies` como grupo
`dev`, `version`); si no, `setup.cfg` (`[options] install_requires`,
`[options.extras_require]`, `[metadata] version`, donde `attr:` y `file:` son dinámicas). El
nombre de `setup.cfg` se lee también cuando `pyproject.toml` declara paquetes pero no
nombre. De cada
especificador PEP 508 solo se toma el nombre, con un regex (sin depender de `packaging`).
`requires = None` (desconocido) con `dynamic = ["dependencies"]` (sus entradas que no son
texto se ignoran), solo `setup.py` o sin declaración legible; `[project]` sin `dependencies` declara un conjunto vacío. Un
especificador sin nombre, o un `include-group` a un grupo inexistente o en ciclo (detalle
`include-group = <grupo>`), da `INVALID_REQUIREMENT` y se ignora; los manifiestos ilegibles ya los avisó el layout.
`ModuleName.distribution` y `ModuleInfo.distribution` dicen qué distribución con nombre
empaqueta cada módulo; el `ParsePlan` lleva las distribuciones, ese mapa y la raíz del
proyecto, y `ParseResult.from_file_results` los pasa al resultado (también en paralelo).
`ParseResult.module_distributions` conserva la distribución de cada archivo nombrado,
también de los que no se pudieron parsear, para que un import a uno de ellos siga contando
entre distribuciones. Dos manifiestos con el mismo nombre (`build_layout`,
`_unique_names`): lo conserva el menos profundo, los demás pierden el nombre (sus módulos no
tienen distribución) y se emite `DUPLICATE_DISTRIBUTION_NAME`.

## 3. Parser de Python (`parsers/python_parser.py`)

Implementación concreta de `LanguageAdapter` usando `ast` de la stdlib.
`PythonAdapter(config: AnalysisConfig)` recibe la config por constructor, así
`parse(files, root)` mantiene la firma del contrato común.

- **`discover_files`**: `os.walk` (ver sección 2.5). El código de tests se
  excluye por defecto (`tests/`, `test/`, `test_*.py`, `*_test.py`,
  `conftest.py`) porque infla el `Ca` de casi todo el proyecto;
  `--include-tests` / `include_tests = true` lo reactiva.
- **`normalize_module_name`**: dotted-path relativo a la *source root* más
  específica que contenga el archivo, colapsando `__init__.py` al nombre del
  paquete. Source roots: `[analysis] source_roots` en `.unskein.toml`; sin
  config, se auto-detecta `src/` (directorio `src` sin `__init__.py`). El root
  del proyecto es siempre la raíz de respaldo — `src/pkg/core.py` →
  `pkg.core`, `scripts/run.py` → `scripts.run`. Las rutas se normalizan con
  `os.path.abspath`, no `resolve()`: un symlink seguido conserva su nombre
  dentro del proyecto.
- **`parse`**: calcula primero los nombres de todos los archivos
  (`ProjectIndex`), luego llama `parse_file(path, name, index, config)` por
  archivo — función de módulo pura y picklable, unidad de trabajo del futuro
  `ProcessPoolExecutor`. `iter_statements` (recorrido en profundidad, en orden de
  código, solo por listas de sentencias, y con el contexto de cada una: `ImportKind`)
  captura:

  | Caso | `target` | `symbol_name` |
  |---|---|---|
  | `import a.b.c` | prefijo más largo existente en el proyecto | `None` |
  | `from a.b import c`, `a.b.c` es módulo | `a.b.c` | `None` |
  | `from a.b import X`, `X` es símbolo | `a.b` | `X` |
  | relativo (`from ..m import X`) | resuelto con `node.level` desde el paquete del archivo | igual |
  | `from x import *` | `x` (fuera de fachada se anota en `ModuleInfo.wildcards`) | `None` |

  Import interno inexistente → ancestro existente más cercano + warning, y la arista
  guarda el nombre pedido (`ImportEdge.requested`); se omite con warning si no hay
  ninguno. Relativo más allá del paquete raíz → warning, se omite. Auto-import → sin
  arista.

  **Módulos virtuales (`VirtualKind`).** `ProjectIndex.virtual` guarda cada módulo sin
  `.py` parseado y su tipo; todos están en `modules`, así que importarlos es exacto y sin
  aviso. `ParsePlan.virtual`/`ParseResult.virtual` (`VirtualModule`: tipo, si se empaqueta
  y la prueba de que existe) viajan al resultado.

  - **Espacios de nombres (PEP 420), `NAMESPACE`.** `ProjectIndex.from_names` los deriva:
    todo prefijo con punto de un nombre importable (sin `/`) que no es un módulo
    (`litellm.types.utils` existe y `litellm.types` no). También están en `packages`
    (`is_namespace`) y `walk_submodules` los atraviesa. Un directorio sin código Python ni
    pruebas nunca lo es. `plan_parse` (`_namespace_owners`, una pasada) dice si una
    distribución empaqueta todos sus módulos y, si todos son de una misma distribución con
    nombre, la añade a `module_distributions`.
  - **Extensiones compiladas (`COMPILED`) y stubs (`STUB`)** (`parsers/native.py`).
    `discover_files` recoge en el mismo recorrido `.pyi`, `.so`, `.pyd` y `.pyx`, con los
    excludes salvo `.gitignore` (`load_evidence_spec`: un binario compilado en su sitio suele
    estar ignorado por git y sí existe; los directorios se podan igual que siempre). Un
    enlace simbólico roto no es prueba. `plan_parse` no los parsea: `find_native_modules` los nombra con el
    layout como si fueran `.py` (el nombre hasta el primer punto:
    `_speed.cpython-314-x86_64-linux-gnu.so` → `_speed`; `__init__.pyi` → el paquete) y
    añade el `module-name` completo de `[tool.maturin]` (`Distribution.native_declarations`,
    con su línea; uno mal formado da `INVALID_MODULE_NAME`). Es `COMPILED` con binario,
    `.pyx` o maturin; `STUB` con solo `.pyi`. No cuenta un nombre que ya es un `.py` (el
    stub de un módulo puro se ignora) ni uno fuera de los paquetes de primer nivel. Son
    nombres importables al derivar espacios de nombres (un `.so` solo en `pkg/fast/` hace de
    `pkg.fast` un espacio de nombres) y un `__init__.pyi` marca un paquete normal que cierra
    el espacio de nombres (sin compilar, Python lo vería como espacio de nombres, pero ese
    stub suele acompañar a un `__init__` compilado o generado; tratarlo como existente evita
    un falso «no existe»). Los imports de un `.pyi` nunca son aristas: describen tipos, no
    lo que el binario importa al ejecutarse.

  Un espacio de nombres es **abierto** cuando todos sus ancestros, el primer segmento
  incluido, también lo son (`google.cloud` en un repo `google-cloud-mylib`): otras
  distribuciones pueden aportar porciones, así que un import bajo él que el proyecto no tiene
  (`google.protobuf`) puede estar instalado. Se queda en aviso, como antes, sin arista ni
  hallazgo (`ProjectIndex.is_open_namespace`). Bajo un paquete normal (`litellm.types`, con
  `litellm/__init__.py`) es **cerrado** y lo que falta es inexistente. Un espacio de nombres
  no tiene código: `from ns import X` solo puede ser un submódulo, y si `ns.X` no existe se
  pide `ns.X` (aviso y, si es cerrado, regla 10).

  **Tipo de import (`ImportKind`)**: `MODULE` (nivel de módulo, también en clases,
  `try/except` e `if`), `LAZY` (cuerpo de una función o método) y `TYPE_CHECKING`
  (cuerpo de un `if TYPE_CHECKING:`, también `typing.TYPE_CHECKING`; se reconoce por
  nombre). Manda el contexto más débil: un import perezoso dentro de un bloque
  `TYPE_CHECKING`, o un bloque `TYPE_CHECKING` dentro de una función, es `TYPE_CHECKING`.
  El `else` de un `if TYPE_CHECKING` y el cuerpo de `if not TYPE_CHECKING` son `MODULE`.

  **Imports protegidos (`ImportEdge.is_guarded`)**: la sentencia está en el **cuerpo** de
  un `try`/`try*` con algún handler que captura `ImportError`, `ModuleNotFoundError`,
  `Exception` o `BaseException` (por nombre o atributo, también en tuplas) o un `except:`
  desnudo, y cuyo cuerpo no termina en `raise` (si relanza, el import sigue rompiendo), o en el cuerpo de un `with` cuyo gestor es `suppress(...)`/`x.suppress(...)` con
  alguno de esos nombres. Los handlers, `else` y `finally` no protegen. La protección se
  hereda hacia los bloques anidados (`block_guarded`, junto a `block_kind` en
  `iter_statements`). Un import protegido es opcional por contrato.
- **Detección de re-exports**: solo en `__init__.py`, cada `ImportFrom`
  interno de un *símbolo* (no de un submódulo) genera
  `ReExport(paquete, módulo_origen, asname or name)`. Con alias, la cadena se
  sigue con el nombre exportado: si un eslabón posterior re-exporta con otro
  nombre, la resolución se detiene en el módulo intermedio. Si un facade expone
  el mismo símbolo más de una vez (típico: `try: from ._fast import X` /
  `except ImportError: from ._slow import X`), **gana el primero en el código**.
  Un `from x import *` dentro de una fachada, con `x` módulo del proyecto, genera
  `ReExport(paquete, x, STAR_EXPORT)`; `star_exports` (sobre `module_exports` de `parsers/exports.py`) calcula los nombres que trae
  (`__all__` literal, o nombres públicos de `x` más los de sus star-imports
  anidados si `x` no declara `__all__`) y `build_reexport_index(re_exports,
  star_names)` los indexa. Un star nunca aporta un nombre que la fachada liga ella
  misma (definiciones, imports explícitos) y, entre varias fuentes, **gana el
  primero en el código**.
  Los imports se recorren en profundidad y en orden de código, así que los avisos
  de un archivo también salen en ese orden.
- **Errores por archivo** → warning, el archivo se omite y el análisis sigue:
  tamaño > `max_file_size_bytes` (ni se lee; `FILE_TOO_LARGE`, detail
  `"<tamaño> > <límite>"`), `OSError`, `SyntaxError` (incluye bytes nulos
  desde 3.12; `line` = línea del error), `UnicodeDecodeError`,
  `RecursionError` (todos `PARSE_ERROR`, detail `"<Excepción>: <mensaje>"`).
- **`detail` por código**: `STAR_IMPORT` → módulo base; `UNRESOLVED_IMPORT`
  → `"nombre -> ancestro"` o solo `"nombre"` si se omitió;
  `RELATIVE_BEYOND_TOP` → el relativo tal cual (`"...m"`);
  `REEXPORT_CYCLE` → `"Símbolo: m1, m2"` (miembros ordenados);
  `REEXPORT_DEPTH_EXCEEDED` → `"Símbolo: módulo"`.

Limitaciones conocidas, documentadas explícitamente (no bugs a "arreglar" sin
discutirlo primero):
- La posición de la sentencia aproxima si un import se ejecuta al importar
  (`ImportKind`). Un ciclo de `import a`/`import b` a nivel de módulo suele funcionar
  si los atributos se usan tarde y solo falla con `from a import nombre`; no se modela
  (es el criterio de pylint). `TYPE_CHECKING` se reconoce por nombre, no por semántica:
  `from typing import TYPE_CHECKING as flag` no se detecta.
- **Star-imports (`from x import *`)**: dentro de una fachada (`__init__.py`)
  y de un módulo `x` del proyecto se siguen: re-exportan el `__all__` literal de
  `x` o, si no lo tiene, sus nombres públicos de nivel de módulo (más los de los
  star-imports anidados de fachadas sin `__all__`). Un `__all__` dinámico (no literal)
  no se sigue en una fachada: se usan los nombres públicos. Fuera de una fachada, la
  sentencia de un módulo del proyecto se anota en `ModuleInfo.wildcards` (línea, módulo;
  también la de un paquete a sí mismo) y el módulo guarda en `star_reads` todo nombre que
  puede leer (`collect_read_names`: `Name` con `Load` en cualquier ámbito, identificadores
  de textos cortos que no son docstrings, el `__all__` literal); la arista se queda como
  está, porque la sentencia carga el módulo. `resolve_indirection` da el aviso
  `STAR_IMPORT` solo si no se pueden saber los nombres (módulo sin parsear o
  `ModuleExports.has_dynamic_all`). Un `from x import *` de un módulo externo es solo una
  arista, sin aviso. La regla 12 calcula el arreglo.
- **Imports dinámicos vía `importlib.import_module()` con strings son
  invisibles** — limitación conocida y común en análisis estático puro.

---

## 3.5. Modelo de concurrencia y paralelización

Aplica principalmente a la etapa de parseo (la más costosa en CPU), pero el
diseño de colas por etapa cubre todo el pipeline `parse → resolve → metrics`.

### Umbral configurable, no paralelización incondicional

```python
@dataclass
class AnalysisConfig:
    parallel_threshold: int = 500          # archivos; por debajo, secuencial
    max_workers: int | None = None         # None = min(os.cpu_count(), 8)
    queue_maxsize: int = 200               # archivos "en vuelo" como máximo
    max_file_size_bytes: int = 5 * 1024 * 1024   # 5 MB; se salta con warning
    per_file_timeout_seconds: int = 30     # por archivo, al recoger resultados
```

**Calibración del umbral (P4.4).** Medido en una máquina de 16 núcleos
(WSL2, Python 3.14) con networkx 3.4.2, Django 5.1.4 y sympy 1.13.3, tomando
los primeros *N* archivos de cada uno; speedup = secuencial / paralelo, mejor
de 3, con el resultado siempre idéntico al secuencial. `spawn` es el método de
Windows y, desde Python 3.14, también el coste aproximado de `forkserver`, el
default de Linux:

| Archivos | fork, 4 workers | spawn, 4 workers |
|---:|---|---|
| 50 | 0,5–0,9× | 0,04–0,12× |
| 100 | 0,6–1,7× | 0,06–0,36× |
| 200 | 0,9–2,1× | 0,22–0,41× |
| 300–400 | 1,8–2,2× | 0,6–1,6× |
| 365–891 (proyecto entero) | 1,9–2,9× | 1,0–2,6× |

Arrancar el pool con `spawn` cuesta unos 130 ms con 2 workers y unos 300 ms
con 16 (≈10 ms por worker), y el speedup deja de crecer pasados 4–8 workers
(Django, 875 archivos, `spawn`: 1,49× con 4 workers, 1,22× con 16). De ahí los
defaults: **umbral 500** (con el 50 anterior el paralelo era entre 2 y 40 veces
más lento en todo lo medido) y **tope de 8 workers** cuando `max_workers` no
está fijado. El número de archivos es un proxy tosco del coste real (Django y networkx
cuestan unos 0,5 ms por archivo y sympy 1,7 ms); `should_parallelize` es el punto
donde una decisión basada en bytes o en tiempos medidos podría sustituirlo.

Por debajo de `parallel_threshold`, el overhead de arrancar
`ProcessPoolExecutor` (serialización, spawn de procesos) supera la ganancia —
proyectos pequeños se parsean secuencial.

La decisión de paralelizar está aislada en una función propia, no inline en
`parse_all`, para que la lógica pueda volverse adaptativa sin tocar el resto
del pipeline:

```python
def should_parallelize(file_count: int, config: AnalysisConfig) -> bool:
    """Umbral fijo hoy; más adelante podría considerar núcleos disponibles,
    tamaño total en bytes de los archivos, tiempos medidos en análisis
    previos, etc. — el contrato con parse_all no cambia."""
    return file_count >= config.parallel_threshold

def parse_all(
    files: list[Path], adapter: LanguageAdapter, root: Path, config: AnalysisConfig,
) -> ParseResult:
    if not should_parallelize(len(files), config):
        return adapter.parse(files, root)
    return _parse_parallel(files, adapter, root, config)
```

### Por qué `ProcessPoolExecutor` y no free-threading

Python 3.14 soporta oficialmente builds sin GIL (free-threaded, PEP 779), lo
que en teoría sería una alternativa más liviana que procesos separados para
paralelizar el parseo de archivos (evita el overhead de serialización entre
procesos). **Se descarta para v0.1** porque el ecosistema de wheels de
extensiones en C (`pydantic-core`, y el futuro `tree-sitter`) no
tiene todavía soporte confiable para el ABI `cp314t`. `ProcessPoolExecutor`
funciona igual en cualquier Python `>=3.12` sin depender de esa madurez.
Reevaluar cuando el ecosistema esté más consolidado — no antes.

### Cola única compartida, no sharding por hash

Para repartir archivos entre workers de una misma etapa, se usa **una cola
única compartida** (`queue.Queue` acotada por `queue_maxsize`), no
sharding estático por hash del path.

Razón: con archivos de tamaño/costo desigual, el sharding por hash puede
producir el "efecto straggler" — si por azar del hash varios archivos costosos
caen en la misma partición, ese worker se vuelve cuello de botella mientras el
resto termina y queda ocioso. Una cola compartida se autobalancea
dinámicamente: cualquier worker libre toma el siguiente archivo, sin importar
cuán desigual sea el costo de cada uno.

El paralelo no usa una `queue.Queue` explícita, sino una **ventana deslizante
de lotes** con el mismo efecto: `_parse_in_pool` envía lotes de archivos al pool
y no deja más de `queue_maxsize` archivos en vuelo (backpressure: no se
materializa todo el trabajo de una vez). Cada worker toma el siguiente lote
libre, así que el autobalanceo es el mismo que el de una cola compartida. Los
resultados se recogen **en el orden de los archivos**, de modo que la salida es
idéntica a la secuencial (determinismo).

```python
plan = adapter.plan_parse(files, root)         # tareas + datos compartidos
with ProcessPoolExecutor(
    max_workers=worker_count(config),
    initializer=_init_worker,                  # variables de módulo del worker
    initargs=(adapter, plan.shared),           # el índice viaja UNA vez por worker
) as pool:
    results = _parse_in_pool(pool, batches, config)
```

- **El índice de módulos se serializa una vez por worker**, no por archivo.
  Enviarlo con cada tarea costaba 23 MiB en total en sympy y crecía de forma
  cuadrática con el proyecto.
- **Lotes** (`batch_size`): entre 1 y 32 archivos, unos 4 lotes por worker, sin
  superar `queue_maxsize`. Con un archivo por mensaje, el IPC añade ≈0,85 ms
  por archivo.
- **Un pool que muere** (`BrokenProcessPool`) no tumba el análisis: se avisa por
  el log y se vuelve a parsear en secuencial.

### Colas por etapa del pipeline (estilo SEDA)

En vez de una sola cola global, cada etapa (`parse`, `resolve`, `metrics`)
tiene su propia cola acotada de entrada y su propio `StageConfig`,
dimensionado según su naturaleza:

```python
@dataclass
class StageConfig:
    max_workers: int | None = None
    queue_maxsize: int = 200

@dataclass
class PipelineConfig:
    parse: StageConfig = field(default_factory=lambda: StageConfig(max_workers=None))   # CPU-bound
    resolve: StageConfig = field(default_factory=lambda: StageConfig(max_workers=2))     # liviano
    metrics: StageConfig = field(default_factory=lambda: StageConfig(max_workers=1))     # NetworkX no paraleliza bien internamente
```

Esto desacopla el ritmo de cada etapa de la siguiente: si el cálculo de
métricas es más lento que el parseo, su propia cola absorbe el backpressure
sin bloquear que el parseo siga avanzando (hasta que esa cola se llena).

### Qué se descarta explícitamente en v0.1, y por qué

- **Pub/sub real (bus de eventos, tópicos, múltiples suscriptores):** el
  proceso es de una sola pasada con un productor y un consumidor lógico por
  etapa — no hay múltiples suscriptores independientes reaccionando al mismo
  evento, que es lo que justificaría esa complejidad. Reconsiderar solo si se
  agrega un modo *watch* (re-análisis incremental al detectar cambios) o
  integración en vivo con un IDE, donde sí habría varios consumidores
  (terminal, IDE, log) reaccionando a los mismos eventos.
- **Hash-sharding para distribuir carga:** diferido explícitamente a una
  eventual arquitectura distribuida en contenedores, donde el hash decidiría
  qué *nodo/contenedor* procesa qué archivos (típicamente sobre una cola
  externa como Redis o SQS, no una `queue.Queue` en memoria) — útil ahí para
  afinidad (mismo archivo siempre al mismo nodo, aprovechando caché local por
  proceso) o para anclar reintentos. No aporta nada sobre una cola compartida
  local, y no se diseña v0.1 anticipando esa arquitectura.

### Archivos anómalos: tamaño, timeout, recursión profunda

Análisis detallado de tres riesgos distintos que un archivo individual
patológico puede introducir, y su mitigación:

**A — `RecursionError` en AST profundamente anidado.** `ast.NodeVisitor` (y
`ast.walk`) son recursivos internamente. Código generado (o algo patológico,
expresiones anidadas miles de niveles) puede agotar el límite de recursión.
Mitigación: capturar `RecursionError` junto con `SyntaxError` /
`UnicodeDecodeError` en el mismo bloque de manejo de errores de
`_extract_imports` — se trata como warning de parseo de ese archivo, no
como crash del comando completo:

```python
try:
    imports = self._extract_imports(tree, module_name, project_modules)
except (SyntaxError, RecursionError, UnicodeDecodeError) as e:
    warnings.append(f"No se pudo parsear {file_path}: {e}")
    continue
```

**B — archivo desproporcionadamente grande** (generado, minificado, vendored).
Parsearlo consume tiempo/memoria sin aportar señal real de arquitectura —
nadie diseña acoplamiento en un bundle generado. Mitigación:
`max_file_size_bytes` (default 5 MB, configurable) — archivos que lo superan
se saltan con warning explícito, **ni siquiera se leen**:

```python
if file_path.stat().st_size > config.max_file_size_bytes:
    warnings.append(f"Archivo {file_path} excede max_file_size_bytes, se omite")
    continue
```

**C — cuelgue de un worker individual sin timeout.** Con lotes compartidos
(no sharding), un archivo pesado ralentiza solo a su propio worker — el resto
sigue tomando trabajo sin bloquearse. Mitigación: `per_file_timeout_seconds` al
recoger resultados, aplicado a cada lote como `timeout × archivos del lote`:

```python
try:
    return future.result(timeout=per_file_timeout_seconds * len(batch))
except TimeoutError:
    ...  # se reintenta el lote archivo por archivo para señalar al culpable
```

Al vencer el plazo de un lote, sus archivos se reenvían de uno en uno y solo
el que vuelve a vencer se omite, con un warning `PARSE_TIMEOUT` (detail = el
límite en segundos); el resto se analiza con normalidad.

**Limitación aceptada y documentada (decisión del mantenedor).** El timeout
solo deja de *esperar* el resultado: no puede cancelar un proceso que ya está
parseando. El worker sigue con ese archivo y, al cerrar el pool, se espera a que
termine, así que un archivo patológico de verdad puede retrasar el cierre del
análisis. Reciclar el proceso afectado (terminar y recrear el pool) resolvería
eso, pero es bastante más complejo y queda diferido. El plazo se cuenta desde
que se empieza a esperar el lote, no desde que empieza a ejecutarse, así que
solo puede ser más generoso que el nominal.

Ningún caso de los tres debe tumbar el análisis completo del resto del
proyecto — mismo principio que ya rige para `SyntaxError`/`UnicodeDecodeError`
desde el diseño original del parser.

## 4. Grafo y métricas (`graph/builder.py`, `graph/metrics.py`)

Toma el `ParseResult` ya resuelto (imports normalizados, re-exports
aplicados) y construye el grafo real.

- **Construcción del grafo**: `networkx.DiGraph`. Solo contiene módulos
  internos del proyecto como nodos — las dependencias externas ya cumplieron
  su función en `is_external` y no aportan valor en el grafo de acoplamiento.
  Son nodos también los módulos aislados (cuentan en el total con Ca=Ce=0) y
  los destinos internos cuyo archivo no se pudo parsear. Una arista por par
  importador/importado, con `weight` = número de sentencias de import. Nodos
  insertados en orden alfabético → recorridos y reportes deterministas.
- **Métricas de acoplamiento** (por módulo):
  - `Ca` (acoplamiento aferente) = `in_degree` — cuántos módulos dependen de este.
  - `Ce` (acoplamiento eferente) = `out_degree` — de cuántos módulos depende este.
  - Ambos cuentan módulos distintos, no el `weight`.
  - `Instability = Ce / (Ca + Ce)`, rango `[0, 1]`.
  - Interpretación: I cercana a 1 = módulo de orquestación/aplicación
    (depende de muchos, nadie depende de él). I cercana a 0 = módulo
    core/utilidad (muy dependido, no depende de nada). Ninguno es "malo" por
    sí solo — lo problemático es Ca y Ce altos simultáneamente, o un módulo
    core que cambia con frecuencia.
- **Detección de ciclos**: `nx.simple_cycles(graph)`. En grafos muy densos el
  número de ciclos puede crecer exponencialmente — se consumen como máximo
  `MAX_CYCLES + 1` (100 + 1) con `itertools.islice`; el extra solo indica si
  hay más (`cycles_truncated`). Cada ciclo se rota para empezar por su módulo
  menor: el mismo ciclo siempre se escribe igual. networkx recorre conjuntos
  internos cuyo orden depende de la semilla del hash de los `str`
  (`PYTHONHASHSEED`), así que el grafo se enumera con etiquetas enteras (índice
  del nombre ordenado): la lista y el punto de truncado son idénticos entre
  ejecuciones (coste medido: 0,7 s con 20.000 nodos y 200.000 aristas).
- **Hallazgos** (`graph/findings.py`, `find_findings(graph, metrics, config)`): reglas
  deterministas sobre el grafo y las métricas, sin LLM. `analyze(result,
  findings_config)` las calcula tras los ciclos y las guarda en `AnalysisResult.findings`
  (`findings_enabled` dice si el informe debe mostrar la sección). Las fachadas
  `__init__.py` quedan excluidas de todas las reglas. Defaults en `FindingsConfig`
  (`[findings]` de `.unskein.toml`, sin flags por umbral; solo `--findings/--no-findings`).

  | Regla | Condición | Defaults |
  |---|---|---|
  | Dependencia inestable | arista A→B con `I(B) − I(A) ≥ gap` y `Ca(A) ≥ min_afferent` | gap 0,5 · min_afferent 2 |
  | Cuello de botella | `Ca ≥ max(P(Ca), mín)` y `Ce ≥ max(P(Ce), mín)` | P90 · mín 5 |
  | Orquestador creciente | `Ce ≥ max(P(Ce), mín)` | P95 · mín 10 |
  | Huérfano | `Ca = 0` y `Ce = 0`, sin puntos de entrada conocidos | — |
  | Violación de capas | arista A→B con capa(A) más baja que capa(B); solo con `[layers]` | — |

  `CouplingMetrics` vive en `graph/coupling.py` y no en `metrics.py`: `findings.py` lo
  necesita y `metrics.py` importa `findings.py`, así que dejarlo en `metrics.py` creaba
  un ciclo que unskein detectaba en su propio código (lo vigila
  `tests/integration/test_self_analysis.py`). `metrics.py` lo reexporta.

  `P(x)` es el percentil por rango más cercano (`graph/percentile.py`, compartido con
  `find_high_coupling`): sin interpolación, siempre un valor real. Se combina con un
  mínimo absoluto porque el percentil solo marcaría siempre a alguien (en un proyecto
  pequeño, cualquier módulo sería «el peor»); el mínimo evita inundar de hallazgos un
  proyecto de pocos módulos. Un módulo puede ser a la vez cuello de botella y
  orquestador. Puntos de entrada: `entry_points.py` (la capa con E/S, llamada desde
  `scan.py`) lee `[project.scripts]` y `[project.gui-scripts]` del `pyproject.toml` de la
  raíz y los pasa, junto a `__main__` y `[findings] entry_points`, en
  `FindingsConfig.entry_points`; así las reglas siguen siendo puras. Un `pyproject.toml`
  ausente no es un error; uno ilegible o inválido se avisa (WARNING) y se ignora. En el
  informe: a lo sumo 10 módulos por tipo; en el contexto de la IA, 5 por tipo con el total
  real, como hechos ya calculados. Los hallazgos **no** cambian el código de salida.

  Calibración medida antes de fijar los defaults:

  | Proyecto | Módulos | Cuellos | Orquestadores | Dep. inestables | Huérfanos |
  |---|---:|---:|---:|---:|---:|
  | swo-aura-rag_api | 281 | 1 (`app_settings`) | 7 | 1 | 1 |
  | unskein (`src`) | 31 | 0 | 2 (`cli`, `scan`) | 0 | 0 |

  Coste medido: 0,05 s con 20.000 nodos y 200.000 aristas.

  Regla de capas (`_layer_violations`, `_layer_of`): `[layers] order` lista las capas de
  la más alta a la más baja como prefijos de paquete; el rango es la posición. Un módulo
  pertenece a la capa de su prefijo más largo que coincida por segmentos completos
  (`app.web` no abarca `app.webhooks`); sin capa, no se comprueba. Hay violación cuando
  el importador está en una capa más baja (posterior en la lista) que el importado. Las
  fachadas quedan excluidas, y se ordenan por par de módulos tras los huérfanos. Sin
  `[layers]` la regla no existe. Validación: cada nombre cumple `LAYER_NAME_PATTERN`, sin
  repetidos, y el error nunca repite el valor. Una capa declarada que no abarca ningún módulo
  (`unmatched_layers`) se avisa (WARNING) en `analyze_project`, para que una errata no
  se lea como cumplimiento. Calibración en swo-aura-rag_api: orden
  declarado (`webapi, application, nexus_ai, core`) 0 violaciones; invertido, 158.
- **Marañas** (`find_tangles`, #8): componentes fuertemente conexas de más
  de un módulo (`nx.strongly_connected_components`, lineal y exacto, nunca
  se trunca). Todo ciclo vive dentro de una maraña, así que dan el tamaño
  real del problema aunque la lista de ciclos se corte en 100: en networkx,
  "100+ ciclos" es en realidad **una maraña de 279 de 288 módulos**.
  Miembros ordenados; marañas de mayor a menor tamaño.
- **Dos niveles de grafo**: `build_graph` guarda en cada arista `kind`, el
  `ImportKind` más fuerte de sus sentencias (`weight` sigue contando todas).
  `cycles` y `tangles` se calculan solo sobre las aristas `MODULE`
  (`import_time_graph`): lo que existe al importar. Ca/Ce, hallazgos, capas, impacto y
  paquetes cuentan todas. `hidden_tangles` (`find_hidden_tangles`) son las marañas del
  grafo completo que no lo son al importar, incluidas las que un import perezoso o de
  tipos agranda: acoplamiento de diseño que no rompe al importar. En pydantic, httpx y
  huggingface_hub, todas las marañas reportadas antes eran de este tipo.
- **"God modules" / alto acoplamiento**: percentil superior (default 90%) de
  `Ca + Ce` combinado, como candidatos que la capa de IA interpretará.
  Umbral por *nearest-rank* sobre todos los módulos (el
  `ceil(p/100·n)`-ésimo menor valor): sin interpolación, siempre es una
  puntuación real y explicable. Empates incluidos, puntuación 0 nunca;
  orden por puntuación descendente y luego nombre.
- **Fachadas con `import paquete as alias`**: `alias.func()` se resuelve hasta el módulo
  que define `func` (ver §2, «Accesos por atributo»). Antes, el paquete raíz acumulaba un
  Ca muy alto (en networkx, 253 de 288 módulos) por dependencias que en realidad iban a
  los módulos que definen cada símbolo. Los usos que no se pueden resolver siguen
  apuntando a la fachada, y ahí sí es un dato real.

### Módulos virtuales en el grafo

`build_graph` pone en el atributo `virtual` (`VIRTUAL_ATTRIBUTE`) el `VirtualKind` de cada
módulo virtual que recibe alguna arista (los que nadie importa no son nodos; los que solo
importan scripts quedan fuera del grafo de módulos, como los scripts). Sin aristas de
salida: Ce = 0, nunca en ciclos ni marañas. Cuentan en el percentil de acoplamiento como
cualquier nodo. `AnalysisResult.virtual` los lista (`namespaces` es una vista). Quedan fuera
de las reglas 1-5 como las fachadas, pero pueden ser destino de una violación de capas.

- Espacios de nombres: Ce 0 es verdad (no tienen código); en paquetes son su propio paquete
  y no suman en «Módulos»; en las reglas 6-9 heredan la distribución de sus módulos.
- Compilados y stubs: el informe muestra Ce `?` e inestabilidad `—` (lo que importan no se
  ve; «0,00» diría «estable»). Son módulos de su paquete padre (nota en la tabla de
  paquetes); su distribución es la de su ruta o la del `pyproject.toml` que los declara.

El informe los cuenta aparte («N módulos + K espacios de nombres + J extensiones compiladas
+ S solo stub», cada sumando solo si > 0) y marca su nombre con *(espacio de nombres)*,
*(extensión compilada)* o *(solo stub)*.

### Regla 10: import de un módulo inexistente (`graph/missing.py`)

`find_missing_modules(result, scripts)`: un hallazgo `MISSING_MODULE` por nombre pedido
(`requested`) con alguna sentencia que rompe: uso `REQUIRED` o `LAZY` (`import_use`). Solo
cuenta código empaquetado que no es script (tests y scripts quedan fuera de los recuentos).
`TYPE_CHECKING` y protegidos quedan como aviso. Un módulo que existe como stub o extensión
compilada está en el índice, así que sus imports no llevan `requested` y nunca son
inexistentes (la regla no lee el disco), y un nombre bajo uno de ellos tampoco se da por
inexistente: el código compilado puede registrar submódulos (`_inside_native`).
`closest` sale del nombre pedido, no del destino tras resolver re-exports. Evidencia:
`required`, `lazy`, `guarded`, `first` (`ruta:línea`), `importers` (hasta 5), `closest`,
`symbols`, `fix`. Arreglo, solo con evidencia y **por símbolo**: `import_from` con
`defined_in` (`símbolo:módulo`, …), `also_defined` (`símbolo:n`, …) y `undefined` cuando un
módulo empaquetado distinto de los importadores **define** alguno
(`ModuleInfo.defined_names`: `def`, `class` o asignación, nunca un import); si ninguno,
`restore_or_remove`. Sin sugerencias por nombre parecido.

### Regla 12: imports con asterisco (`graph/stars.py`)

**Opcional** (`AnalysisConfig.star_fixes`, `--star-fixes`, `[analysis] star_fixes`; apagada por
defecto): releer los módulos implicados cuesta entre un 15 y un 20 % en litellm (mediana 2,77 s apagada, igual que `develop`; 3,10 s encendida). Apagada, el
parser no guarda lecturas ni imports dinámicos (`ParsePlan.star_fixes` → `ParseResult.star_fixes`),
`resolve_indirection` da un `STAR_NOT_ANALYZED` por cada sentencia de un módulo del proyecto fuera
de fachada (las externas y la estrella de un paquete a sí mismo no avisan), `analyze` no calcula
`summarize_wildcards` y no hay hallazgo. Encendida, `STAR_NOT_ANALYZED` desaparece y
`STAR_IMPORT` queda solo para lo que no se puede saber.

`summarize_wildcards(result, scripts)`: para cada `from B import *` fuera de fachada de
código empaquetado que no es script, los nombres que necesita y el arreglo.

Principio: **un arreglo solo se da si se puede demostrar que es seguro; si no, se dice por
qué**. Ante la duda un nombre se conserva. Un test de propiedad aplica los arreglos tal cual y
ejecuta Python antes y después (`tests/unit/test_wildcard_safety.py`, con los 78 escenarios de
la segunda revisión en `wildcard_scenarios.py`).

- **Lo que trae** (`wildcard_names` en `parsers/indirection.py`, compartido con el aviso): el
  `__all__` literal de B o, sin él, sus nombres públicos, los ligados de formas que pueden no
  ocurrir (`for`, `with`, walrus, `match`, `except … as`, `global` en funciones), los
  submódulos que su `__init__` importa y los de sus estrellas anidadas. `None` (sin entrada,
  aviso `STAR_IMPORT`) si algún módulo del camino no se parseó, tiene `__all__` dinámico o es
  **incierto** (`StarSurface.uncertain`: una estrella de un módulo externo, una estrella dentro
  de un bloque, o `globals()`/`vars()`/`exec`).
- **Superficie** (`ModuleInfo.surface`, `StarSurface`): el parser solo pone lo barato
  (`__all__` dinámico, estrella externa); `resolve_indirection` (`_with_surfaces`) vuelve a
  leer solo los módulos que algo importa con asterisco y calcula `module_surface`: los
  nombres **condicionales** (que pueden quedar sin ligar: solo dentro de un bloque, bajo
  `TYPE_CHECKING`, solo anotados, borrados con `del`, o ligados de forma suelta) y si es
  incierto.
- **Proveedores** (`_providers`): todas las estrellas de M que traen un nombre lo conservan
  (ramas alternativas). Los nombres que M liga por su cuenta también se conservan: un import
  explícito de más mantiene el significado en cualquier orden.
- **Demanda** (`_demand`, punto fijo): lo que M lee (`stars.reads`, con `del x` y `x += 1`),
  lo que cualquier módulo analizado importa de M o lee como atributo de M (para paquetes, el
  `accessed` del parser; para módulos, `collect_attribute_reads` relee solo los importadores
  de módulos con estrellas) y lo que necesitan quienes importan M con asterisco. M necesita
  **todo** lo que traen sus estrellas cuando se usa suelto, se carga por nombre
  (`importlib.import_module`/`__import__` con un literal, `stars.dynamic_imports`), una
  estrella suya es desconocida, o es una fachada sin `__all__` con estrellas (API pública:
  código de fuera puede leer cualquier nombre).
- **Arreglo** (`WildcardFix`), en este orden: `no_fix` con `cycle` si importador y módulo están
  en un ciclo de imports al importar (lo que trae la estrella depende del orden); `no_fix` con
  `submodule` si M lee un submódulo del paquete que otro módulo puede haber cargado; `remove`
  si no necesita nada; `no_fix` con `conditional` si un nombre necesario es condicional; si
  no, `explicit` con `from B import …` (siempre desde B). `remove_self` para `from . import *`
  de un paquete sin `__all__`. Notas: `kept_for` (por módulo que lo necesita, o `ANY_READER`),
  `defined_elsewhere` (un import con alias no da nota) y `external`.
- `find_wildcard_imports`: un hallazgo `WILDCARD_IMPORT` por módulo B, con evidencia `kind`,
  `importers`, `statements`, `names`, `used_min`, `used_max`, `unused_statements`,
  `no_fix_statements`, `reexported`, `fixes` (para la IA: hasta 5 sentencias y 20 nombres) y
  `fixes_total`. El informe lista todos los hallazgos, sentencias y nombres.
- Límites: los tests solo cuentan si se analizan (`--include-tests`); el arreglo cambia el
  espacio de nombres de M para código de fuera del proyecto (salvo en fachadas, que conservan
  todo); no se ven `eval` de nombres calculados ni `importlib.import_module` con un nombre no
  literal. Coste en litellm: unos 0,5 s (releer 20 importadores y 40 módulos con estrellas).

### Regla 13: fugas de API (`graph/leaks.py`)

**Opcional** (`OptionalRules.api_leaks`, `--api-leaks`, `[analysis] api_leaks`; apagada por
defecto): suma unos 0,05 s sobre 0,37 s de resolución y análisis en litellm (≈ 2 % de un análisis
completo, dentro del ruido entre ejecuciones). Apagada, `ImportEdge.written` no se rellena
(`ParseResult.api_leaks` lo decide en `resolve_indirection`), `analyze` no llama a
`summarize_leaks` y, si `[api]` declara algo, sale `API_CONTRACT_IGNORED`.

Una fuga es un import de **fuera** (otro primer segmento, o otra distribución con nombre) a un
módulo que el paquete mantiene interno, o que rodea una fachada que ya ofrece el nombre.

- **Módulo escrito**: el análisis trabaja con aristas ya resueltas (`from lib import x` apunta al
  módulo que define `x`). `ImportEdge.written` guarda lo que el autor escribió cuando la
  resolución cambia `target`; la clasificación usa `written or target`, así que quien ya pasa
  por la fachada no es una fuga. `ImportEdge.alias` conserva el `as` del arreglo.
- **Clasificación** (`classify_module`): el prefijo más largo de `[api]` entre `public` e
  `internal` (por segmentos); si ninguno coincide, un segmento `_nombre` (no dunder) lo hace
  interno; el resto es público. Un módulo `public` solo cuenta si un paquete **ancestro** público
  re-exporta ese nombre (`_offers`, a partir del índice de re-exports): tipo `bypass`.
- **Arreglo** (`_fix`), por sentencia y por nombre: `from <fachada> import <nombre>` con la
  fachada ancestra pública más cercana. Seguro porque Python ejecuta el `__init__` de cada
  ancestro antes de importar el submódulo. En este orden: `module_import` (la línea no es un
  `from <escrito> import <nombre>` normal: `import a.b as c` con `c.nombre` también da aristas
  con símbolo, y reescribir su línea quitaría la ligadura), `no_public_path` o `not_ancestor`
  (nadie lo ofrece / solo un paquete que no es ancestro; el `__init__` del propio consumidor no
  cuenta), `guarded` (el re-export está en un `try`), el estado de **cada módulo por el que pasa
  el nombre**, tanto en el camino de la fachada como en el del módulo escrito (`_hop_status` con
  `parsers.exports.name_binding`: un único `from x import nombre` directo en el cuerpo, sin
  renombrar, sin otra ligadura —`for`, `with`, `except as`, `match`, morsa, `del`, `global`,
  estrella que lo traiga dos veces— ni escritura del espacio de nombres): `conditional`, `renamed`
  o `rebound`; un submódulo de la fachada con ese nombre (`rebound`: al importarlo se
  sobrescribe); y `cycle` (el consumidor es alcanzable desde la fachada por aristas `MODULE`: al
  cargarla ya lo importa). Una fachada que solo ofrece el nombre de forma `conditional`,
  `renamed` o `rebound` **no ofrece ese objeto** y rodearla no es un `bypass`
  (`BYPASS_REASONS`: solo `guarded` y `cycle` siguen contando).
  Un test de propiedad aplica los arreglos con `ast` y ejecuta Python antes y después
  (`tests/unit/test_api_leak_safety.py`, 46 escenarios en `api_scenarios.py`, 31 de ellos los de
  la revisión final); en litellm, los 26 arreglos aplicados en una copia dejan importando igual los
  2.642 módulos que se pueden importar (los otros 183 fallan igual por dependencias que faltan).
- `find_api_leaks`: un hallazgo `API_LEAK` por módulo escrito, evidencia `kind`, `reason`,
  `consumers`, `roots`, `statements`, `fixed`, `no_fix`, `fixes` (para la IA, hasta 5) y
  `fixes_total`. El informe lista todas las sentencias.
- Límites: los nombres que una fachada sirve desde un `__getattr__` (carga perezosa, como
  `litellm.CustomLogger`) no son ofertas; una función que la fachada llama al cargarse y que
  importa al consumidor, `importlib` y un `lib.Nombre = …` desde otro módulo no se siguen. El
  acceso por atributo a un submódulo privado desde un paquete público
  (`import lib` + `lib._x.f()`) se clasifica por el módulo escrito (`lib`); un nombre privado
  tomado de un módulo público no es fuga; las fugas dentro del mismo paquete raíz las cubre
  `[layers]`.

### Frontera nativa y regla 11 (`graph/native.py`)

Antes, `resolve_indirection` lleva la protección de la fachada al importador: si un
`__init__.py` importa un nombre dentro de un `try` para errores de import
(`ReExport.is_guarded`, `guarded_reexports`, `passes_guard`), quien lo toma de la fachada
tampoco falla sin el módulo, y su arista queda protegida.

`summarize_native(result, graph, scripts)`: un `NativeModule` por módulo `COMPILED`/`STUB`
que algún módulo importa (un binario que nadie importa, como una biblioteca de ctypes, no
dice nada), ordenado por nombre, con su prueba, su Ca y sus usos desde código empaquetado que no es
script (tests y scripts fuera): `required`, `lazy`, `guarded` (`import_use`), `type_only`
(`TYPE_CHECKING`), todos los `ruta:línea` sin protección (`unguarded`) y el primero
protegido. `works_without` = ningún uso sin protección. Se calcula siempre
(`AnalysisResult.native`) y el informe lo muestra en «Frontera nativa», con la nota de que
lo que importa el código compilado, y los ciclos que pasen por él, no se ven.

`find_optional_native_required(natives)` (regla 11, `OPTIONAL_NATIVE_REQUIRED`): un hallazgo
por módulo con **algún uso protegido** (el código cuenta con que falte) **y algún uso
requerido o perezoso sin protección**. Sin ningún uso protegido no hay hallazgo: la
extensión es obligatoria y el código es coherente. Evidencia: `kind`, `guarded`,
`first_guarded`, `required`, `lazy`, `unguarded` (hasta 5), `unguarded_total`, `fix`
(`guard_or_drop_fallback`: protegerlos igual o quitar el respaldo). Límite: no sigue el flujo
de control, así que una comprobación previa (`if available():`) no se ve; el texto pide
verificar cada línea.

### Hallazgos entre distribuciones (`graph/distributions.py`)

`analyze_distributions(result, scripts)` cruza lo que declara cada distribución con nombre
con cómo usa sus imports; se calcula siempre (la tabla de instalabilidad lo necesita) y sus
hallazgos solo se añaden a `AnalysisResult.findings` con los hallazgos activados. Sin
distribuciones con nombre no hace nada.

- **Uso** (`import_use`): `REQUIRED` (nivel de módulo, sin proteger), `LAZY` (en una función,
  sin proteger), `GUARDED` (`is_guarded`); los `TYPE_CHECKING` se ignoran. Los que rompen
  instalada sola son `REQUIRED + LAZY`.
- **Aristas** (`DistributionEdge`): cada import interno de un módulo de A (que no sea script)
  a un módulo parseado de B ≠ A suma en A → B, con su primera ubicación por uso
  (`ruta:línea` POSIX relativa a la raíz; los módulos se recorren en el orden de esa ruta,
  igual en todas las plataformas). Su `DependencyStatus` sale del manifiesto de A:
  `REQUIRED`, `OPTIONAL` (con los extras que la declaran), `UNDECLARED` (con los grupos de
  dependencias que la listan, si alguno: un grupo nunca se instala con el paquete) o `UNKNOWN`
  (`requires = None`). Un import a código no empaquetado (`is_packaged=False`, ni script ni
  nombrado por ruta) se agrupa por su primer segmento (`UnpackagedUse`), con el directorio
  más profundo que contiene todos sus archivos. Un import a lo que empaqueta una
  distribución sin nombre (solo `setup.py`) no cuenta: es una dependencia que no se puede
  nombrar.

| # | `FindingKind` | Se dispara | `modules` | Arreglo (`fix`) |
|---|---|---|---|---|
| 6 | `UNDECLARED_DEPENDENCY` | arista `UNDECLARED` con usos que rompen | `(A, B)` | `add_dependency`: `"B>=versión"` (o `"B"`) en `[project] dependencies` / `[options] install_requires`, o `B = ">=versión"` (o `"*"`) en `[tool.poetry.dependencies]`, del manifiesto de A |
| 7 | `OPTIONAL_REQUIRED` | arista `OPTIONAL` con usos `REQUIRED` | `(A, B)` | `promote_or_guard`: pasarla a requeridas o proteger el import |
| 8 | `UNPACKAGED_IMPORT` | import de código no empaquetado con usos que rompen | `(A, segmento)` | `package_or_move`: ese directorio dentro de un paquete de A o entre sus paquetes |
| 9 | `DISTRIBUTION_CYCLE` | componente fuertemente conexa de ≥ 2 distribuciones (todas las aristas) | miembros ordenados | `cut_edge`: aristas a cortar, la de menos usos que rompen primero, repitiendo hasta que no quede ciclo |

La evidencia es plana (números y cadenas cortas); el detalle de cada arista del ciclo vive
en `AnalysisResult.distribution_edges`. `AnalysisResult.distributions` lleva un
`DistributionSummary` por distribución: módulos, distribuciones que usa, `installable`
(`False` si es origen de un hallazgo 6-8; `None` con dependencias desconocidas y sin hallazgo
8) y `blocker` (`ruta:línea → destino` del más grave: 8, luego 6, luego 7).

### Ca interno y consumidores (`graph/scripts.py`)

Ca cuenta dependencias desde dentro del sistema medido (Martin): un consumidor externo
no forma parte de él. Un *script* es un archivo que ninguna distribución empaqueta
(`is_packaged=False`) y que nadie importa (Ca = 0 contando todos los `ImportKind`); los
nombrados por ruta lo son siempre. Los entry points declarados nunca son huérfanos. El
grafo completo conserva las aristas script → módulo, pero Ca, Ce,
inestabilidad, impacto, marañas, ciclos, percentil y tabla de paquetes se calculan sobre
el subgrafo de módulos (`nx.subgraph_view`, sin copia). `CouplingMetrics.consumers` es el
número de scripts distintos que importan el módulo. Los scripts no se evalúan en
huérfano, orquestador, cuello de botella ni dependencia inestable; la violación de capas
sí los evalúa, y la comprobación de que las capas declaradas coinciden con algún módulo
también los cuenta. Un módulo que solo importan scripts sigue siendo módulo y nunca es
huérfano.

### Impacto transitivo y paquetes (`graph/impact.py`, `graph/packages.py`)

- **Radio de impacto** (`impact_radius(graph, modules)`): para cada módulo, cuántos módulos
  dependen de él directa o indirectamente, es decir sus ancestros en el grafo (`a -> b`
  significa que `a` importa a `b`). El propio módulo no cuenta, pero los demás miembros de
  una maraña a la que pertenece sí. Cuesta un recorrido del grafo por módulo, así que
  `analyze` lo calcula solo para el conjunto que el informe muestra: los 15 primeros de la
  tabla de acoplamiento más los 10 primeros cuellos de botella (`AnalysisResult.impact`).
  Coste medido: 0,44 s para 25 módulos en un grafo de 20.000 nodos y 200.000 aristas.
- **Resumen por paquetes** (`summarize_packages(graph, depth, facades=...)`): `package_of`
  asigna cada módulo a un paquete. Una fachada `__init__` es el paquete mismo, nombrado por
  los primeros `depth` segmentos de su nombre. Un módulo normal pertenece al paquete en el
  que está, recortado a `depth` segmentos (`min(depth, segmentos - 1)`): `core.db` está en
  `core` con profundidad 1, 2 o 5. Solo un módulo sin paquete encima (un archivo suelto de
  primer nivel, como `manage`) va a `ROOT_PACKAGE` (`"(root)"`). Ca y Ce cuentan paquetes
  distintos, no módulos, y los imports dentro de un mismo paquete se ignoran. Los paquetes
  salen ordenados por `Ca + Ce` descendente y luego por nombre; las dependencias, por número
  de imports descendente y luego por nombres. Coste medido: 0,013 s con 20.000 nodos y
  200.000 aristas. Resultado en `AnalysisResult.packages` y `.package_edges`.
- **Profundidad automática** (`summarize_project_packages(graph, depth, facades=...)`):
  `package_depth` es `int | None` y por defecto `None`. Con un número se usa tal cual. Con
  `None` se resume a `AUTO_START_DEPTH` (1) y, si el resultado es un único paquete que no es
  `ROOT_PACKAGE` (todo el proyecto cuelga de un solo paquete de primer nivel, como `unskein`),
  se resume una vez más a `AUTO_START_DEPTH + 1` y se devuelve ese. Si no, se queda con el
  primero. Nunca baja más de un nivel.
- `package_depth` vive en `[findings]`, pero el resumen por paquetes **no** depende de
  `enabled`: se calcula también con los hallazgos desactivados. El informe lo muestra solo
  con dos o más paquetes (a lo sumo 15 paquetes y 10 dependencias); la IA recibe las 10
  mayores dependencias con su total real y el impacto de los cuellos de botella. Nada de
  esto cambia el código de salida.
- Calibración medida:

  | Proyecto | Paquetes | Impacto máximo |
  |---|---|---|
  | swo-aura-rag_api | `core` (81 módulos, Ca 5), `nexus_ai`, `application`, `webapi`, `tools`, `docs` | `core.logging.logger` 152, `core.configuration.load_env` 110, `core.configuration.app_settings` 75 |
  | unskein (`src`) | profundidad automática (un solo paquete de primer nivel, baja a 2): `unskein` (14 módulos), `unskein.graph` (8), `unskein.parsers` (6), `unskein.ai` (4), `unskein.report` (2) | `unskein.config` 16 (0 marañas) |

Output consolidado (`AnalysisResult`): `graph`, `coupling_metrics`, `cycles`,
`high_coupling_modules`, `parse_warnings`, `cycles_truncated`, `tangles`, `findings`,
`findings_enabled`, `impact`, `packages` y `package_edges`.
`analyze()` es composición pura `build_graph → compute_coupling → find_cycles →
find_high_coupling → find_findings → summarize_project_packages → find_tangles →
impact_radius` y espera un `ParseResult` ya pasado por `resolve_indirection`. Este objeto es
el punto de unión entre el análisis determinista y la interpretación por IA/reporte.

### `unskein untangle` (`untangle.py`, `graph/steps.py`, `graph/untangle.py`, `report/untangle.py`)

Para cada maraña, propone qué imports cortar y con qué refactor, y simula el resultado.

- **Alcance.** Por defecto el grafo es el de imports que se ejecutan al importar (el mismo
  de las marañas del escaneo). Con `--all-edges` se usa el grafo completo e incluye el
  acoplamiento oculto (imports dentro de funciones o bajo `TYPE_CHECKING`). **Todas** las
  marañas se planifican y se simulan; `--max-tangles` (`DEFAULT_MAX_TANGLES = 5`) solo limita
  cuántas detalla el informe. `scan.parse_sources` y `scan.resolve_parsed` comparten el parseo con `scan`, así que los
  `exclude` y `include_tests` de `.unskein.toml` se respetan igual. Las advertencias del
  parseo (archivos saltados) se cuentan en `UntanglePlan.warnings` y el informe las señala en
  una línea, porque un archivo saltado puede esconder una maraña.
- **Evidencia** (`parsers/usage.py`). `collect_import_evidence(module, pairs, *, kinds,
  encoding)` vuelve a leer **solo los módulos que están dentro de una maraña** y devuelve un
  `ImportEvidence(file_path, lines, symbols, contexts, postponed_annotations, bound_names)`:
  líneas del import, símbolos usados, `UseContext` de cada uso (`ANNOTATION`, `FUNCTION`,
  `MODULE`), si el módulo tiene `from __future__ import annotations` y los nombres que el
  import enlaza. Un conjunto vacío de contextos significa «desconocido» (`NO_EVIDENCE`) y
  nunca habilita un paso que lo exija.
  Releer todo es lo que domina el tiempo: durante la calibración, releer todos los módulos de litellm costaba 8 s; releer solo los de las marañas deja la ejecución completa de `untangle` en litellm en unos 3,5 s.
- **Pasos y costes** (`StepKind`, `STEP_COSTS`). `choose_step` elige el aplicable más barato:

  | Paso | Coste | Cuándo aplica |
  |---|---|---|
  | `TYPE_CHECKING` | 1 | todos los usos son anotaciones que no se evalúan al importar: con `from __future__ import annotations`, o entre comillas (`UseContext.QUOTED`). Sin eso la firma `def f(x: B)` se evalúa al definirse en Python 3.12 y 3.13 (3.14 las evalúa de forma perezosa) y mover el import bajo `if TYPE_CHECKING:` da `NameError` |
  | `BYPASS_FACADE` | 2 | el destino es una fachada de paquete, salvo que la fachada defina ella misma todos los nombres importados (ni reexportados ni submódulos: no hay otro sitio de donde importarlos); un import del módulo entero lo admite siempre |
  | `LAZY` | 3 | todos los usos están dentro de funciones; o en funciones y anotaciones si el módulo tiene `from __future__ import annotations` (sin él, las anotaciones de firmas y de nivel de módulo o clase se evalúan al importar y darían `NameError`) |
  | `MOVE_SYMBOL` | 4 | a lo sumo `MAX_MOVABLE_SYMBOLS = 2` símbolos |
  | `EXTRACT_SHARED` | 6 | siempre: es el recurso cuando ningún otro paso aplica |
  | `PACKAGE_STRUCTURE` | 1000 | una fachada importa a su propio descendiente (único paso posible) |

  `LAZY` y `TYPE_CHECKING` no se ofrecen (se quitan los contextos de la evidencia) cuando:
  el import ya es perezoso o está bajo `TYPE_CHECKING`; con `--all-edges`, para **toda**
  arista, porque el objetivo es el acoplamiento de diseño y esos pasos lo conservan; y
  cuando otro módulo lee en ejecución, a través del módulo origen, alguno de los nombres
  que ese import enlaza: mover `a → b` dentro de una función rompería a `c` si hace
  `from a import Thing`, `from pkg import a` + `a.Thing`, `import pkg.a` + `pkg.a.Thing`,
  `from a import *` o usa `a` suelto (`getattr(a, …)`). `collect_names_read_from` mira los
  imports **tal como se escriben** (`scan.parse_sources`, antes de resolver re-exports, que
  apuntarían `c` al módulo que define el nombre y ocultarían el paso por `a`); los imports
  bajo `TYPE_CHECKING` no cuentan. Los accesos por atributo que el parser no registró (import
  de un módulo entero que no es paquete, o de un paquete enlazado más de una vez o sin usos
  registrados) se buscan releyendo solo esos importadores; un
  importador ilegible cuenta como si leyera todos los nombres. Cada cadena se recorre por los
  submódulos del proyecto (`walk_submodules`, compartido con `resolve_access`) y el nombre
  enlazado se atribuye al módulo al que apunta (`import pkg.a` enlaza `pkg`, no `pkg.a`).
  Una cadena que termina en el propio submódulo (`getattr(pkg.a, n)`) lo usa suelto y cuenta
  todos sus nombres. Límites: un paquete antecesor usado suelto (`getattr(pkg, n)`) no se
  sigue hasta sus submódulos; un submódulo que la fachada expone con otro nombre
  (`from pkg import a as alpha` en `__init__.py`) o que llega por `from pkg import *` no se
  sigue hasta él; y una cadena literal igual al nombre (`provider="ollama"`) cuenta como uso
  suelto, el mismo criterio conservador de la fase 0b (en litellm, 2 pasos `LAZY` pasan a
  `MOVE_SYMBOL` por esto).
- **Por qué `PACKAGE_STRUCTURE` es prohibitivo y por qué existe `BYPASS_FACADE`.** En networkx,
  14 de 15 cortes eran aristas fachada a hijo propio y con costes planos el algoritmo las
  elegía porque todas cuestan igual. Con coste 1000 solo quedan las inevitables (3). Esas
  aristas se resuelven casi siempre importando desde el módulo que define el símbolo, así que
  se añadió `BYPASS_FACADE`: 29 de 32 cortes en networkx y 2 de 3 en aiohttp (el
  tercero, `aiohttp.http → aiohttp`, importa `__version__`, definido en la propia fachada).
- **Cortes** (`find_cuts`). Conjunto de aristas de realimentación de coste mínimo:
  Eades–Lin–Smyth ponderado (ordenación de nodos) más una pasada que reañade las aristas
  cortadas que no reabren ningún ciclo. Es una **heurística**, no el óptimo (el problema es
  NP-difícil), pero **determinista**: mismo grafo, mismos cortes. `plan_tangles` lo aplica a
  cada maraña.
- **Simulación** (`simulate`). Quita todos los cortes y recalcula marañas y ciclos sobre el
  grafo del alcance. El acoplamiento se recalcula sobre todas las dependencias quitando solo
  los cortes estructurales (`STRUCTURAL_STEPS`: `BYPASS_FACADE`, `MOVE_SYMBOL`,
  `EXTRACT_SHARED`, `PACKAGE_STRUCTURE`): un import perezoso o bajo `TYPE_CHECKING` sigue
  siendo una dependencia y sigue contando en Ca/Ce. Es **optimista**: supone que cada paso
  se aplica sin crear dependencias nuevas.
- **Informe** (`render_untangle`). Texto «etiqueta: valor», coste por corte y nota de
  heurística tras la simulación. Límites: `MAX_CUTS_SHOWN = 30`, `MAX_CHANGES_SHOWN = 15`,
  `MAX_MEMBERS_SHOWN = 10`, `MAX_SYMBOLS_SHOWN = 3`; sugiere `--all-edges` si no se usó.
- **Calibración medida.** Con costes planos, 14 de 15 cortes de networkx eran aristas
  fachada a hijo propio (de ahí el coste de `PACKAGE_STRUCTURE` y `BYPASS_FACADE`). Resultado
  final de esta rama, sin `--all-edges`: networkx 32 cortes (29 `BYPASS_FACADE` y 3
  `PACKAGE_STRUCTURE`), rich 28 (27 `MOVE_SYMBOL`, 1 `LAZY`; tras exigir anotaciones pospuestas o entre comillas, ya no sale ningún `TYPE_CHECKING`), aiohttp 3
  (2 `BYPASS_FACADE`, 1 `MOVE_SYMBOL`), botocore 2 (1 `LAZY`, 1 `MOVE_SYMBOL`) y litellm 240
  (143 `BYPASS_FACADE`, 79 `LAZY`, 17 `MOVE_SYMBOL`, 1 `EXTRACT_SHARED`; unos 6 s; con
  `--prove` 77 `LAZY` probados y 0 rotos). Con `--all-edges` (solo pasos estructurales): rich 58 cortes en 2 marañas
  (54 `MOVE_SYMBOL`, 4 `EXTRACT_SHARED`), aiohttp 28 (22 `MOVE_SYMBOL`, 4 `EXTRACT_SHARED`,
  2 `BYPASS_FACADE`) y pydantic 57 en 2 marañas (47 `MOVE_SYMBOL`, 10 `EXTRACT_SHARED`).
  Todos con 0 marañas y 0 ciclos tras la simulación, y el mismo resultado con cualquier
  `PYTHONHASHSEED`. Los cortes cuestan menos de 35 ms; el tiempo lo domina la relectura de
  evidencia.

- **Prueba** (`--prove`, `prove.py`, `parsers/rewrite.py`, `probe.py`, `graph/proof.py`).
  Aplicar los cortes a una copia y comprobar cada uno es lo que ninguna herramienta que
  midimos hace (pylint, pydeps, grimp, import-linter, tach y ruff señalan o nominan
  dependencias; ninguna demuestra el corte). Flujo: (1) `copy_project` copia los archivos
  descubiertos y los manifiestos que nombran su distribución a un directorio temporal;
  (2) los cortes de cada archivo se planifican contra el árbol original y se aplican de una
  vez (`rewrite_source`), porque aplicarlos uno a uno desplazaría los números de línea del
  resto; (3) el resultado se vuelve a parsear y se descarta si no compila (`UNREADABLE`);
  (4) `_reanalyze` repite el análisis sobre la copia; un corte es `PROBADO` si su arista ya
  no está en el grafo y `ROTO` (`EDGE_REMAINS`) si sigue. Se reescriben `LAZY`, `TYPE_CHECKING`,
  `POSTPONE_ANNOTATIONS` (coste 2) y `BYPASS_FACADE` por símbolo; `MOVE_SYMBOL`,
  `EXTRACT_SHARED` y `PACKAGE_STRUCTURE` son `NOT_PROVEN` `NEEDS_DESIGN`, o el olor de diseño
  que muestran (`BASE_KNOWS_SUBCLASS`, `CONFIG_SNAPSHOT`, de `graph/smells.py`).
- **`BYPASS_FACADE` por símbolo.** Las aristas ya apuntan al módulo que define cada nombre, así
  que un corte `BYPASS_FACADE` con símbolos casi no existe: en litellm los 143 son `import
  litellm` sin símbolos. Reescribir cada `litellm.X` por un import directo cambia el
  comportamiento cuando `X` es estado que alguien reasigna (`litellm.api_key = ...`), así que
  esos nombres nunca se reescriben. Primero el plan prefiere `LAZY` a un desvío cuando el
  `import pkg` solo se lee dentro de funciones (`_bypass_applies` devuelve falso si `_lazy_applies`
  se cumple). Cuando hay lecturas al importar, `ProjectFacts.definers_read` pregunta a
  `DefinerIndex.definer(fachada, nombre)` (`graph/definers.py`), que solo responde si el nombre
  no se reasigna en el proyecto (`obj.n = ...`, `del obj.n`, `setattr`/`delattr` con cadena
  literal), no es un submódulo de la fachada, no pasa por una reexportación con guarda, cada
  salto lo liga una sola vez con un import plano y el origen lo define una vez como `def` o
  `class` de nivel superior. Si algún nombre leído al importar no cumple, el corte queda
  `NOT_PROVEN` `MUTABLE_ATTRIBUTE`; si cumplen todos, `_plan_bypass` reescribe esas lecturas a
  `from <definidor> import X`, y las lecturas dentro de funciones conservan `import pkg`,
  movido a ellas. Límite declarado: código fuera del proyecto que reasigne `pkg.X`.
- **Un import de un paquete ancestro no tiene efecto que retrasar.** `import pkg` dentro de
  `pkg.sub` busca en `sys.modules` un paquete que Python ya cargó (el padre se importa antes
  que el hijo), así que `Move.already_loaded` omite la comprobación `_runs_at_import` (clases
  construidas al importar cuyos métodos leen el nombre) solo para sentencias `import nombre`
  de un único nombre sin puntos. La sentencia decide, no el corte: `import litellm` también
  produce cortes hacia `litellm.main` cuando el módulo lee `litellm.main.x`.
- **Qué rechaza el reescritor** (`RewriteRefusal`, mismos valores que `ProofReason`): el import
  no está a nivel de módulo (`NESTED_IMPORT`, p. ej. dentro de `try`); comparte línea con otra
  sentencia o termina en `;` (`MULTIPLE_STATEMENTS`); es `import *` (`STAR_IMPORT`); el nombre
  se lee al importar el módulo (`READ_AT_IMPORT`: nivel de módulo, decoradores, valores por
  defecto, cuerpo de clase, anotaciones evaluadas); no lo lee ninguna función
  (`NO_READER`); el nombre se vuelve a ligar en el módulo o la función lo reutiliza como
  parámetro, asignación, `global`, `def`, `class`, `except as`, `match` o `del`
  (`NAME_REUSED`); está en `__all__` (`EXPORTED`); la primera sentencia de la función comparte
  línea con el `def` (`INLINE_BODY`). `TYPE_CHECKING` rechaza además anotaciones evaluadas
  (`ANNOTATIONS_EVALUATED`), lecturas en ejecución (`READ_AT_RUNTIME`) y un `TYPE_CHECKING`
  ligado a otra cosa. Posponer anotaciones rechaza módulos que importan bibliotecas que leen
  anotaciones en ejecución o usan `get_type_hints`, `singledispatch` o `__annotations__`
  (`RUNTIME_ANNOTATIONS`, constantes `RUNTIME_ANNOTATION_PACKAGES`/`_NAMES`), y el desvío
  rechaza nombres leídos al importar que no son estables (`MUTABLE_ATTRIBUTE`). El texto se edita por posiciones de `ast` (nunca `ast.unparse`), así que
  comentarios, CRLF, BOM y la codificación declarada se conservan byte a byte salvo lo movido.
- **`NameError` en Python 3.12/3.13.** `def f(x: B)` evalúa `B` al definir la función; mover
  su import bajo `if TYPE_CHECKING:` falla en 3.12 y 3.13 (3.14 evalúa las anotaciones de forma
  perezosa, PEP 649). Por eso `TYPE_CHECKING` solo se ofrece con `from __future__ import
  annotations` o anotaciones entre comillas (`UseContext.QUOTED`); antes se ofrecía siempre que
  todos los usos fueran anotaciones. `POSTPONE_ANNOTATIONS` cierra el hueco: añade ese import
  (tras el docstring, el shebang y la cookie de codificación, antes de decoradores) y mueve
  el import como `TYPE_CHECKING` o `LAZY`.
- **Reglas de nombre del reescritor.** Un `import pkg.sub` de nivel de módulo ligado sin `as`
  enlaza el mismo objeto que `import pkg`, así que no bloquea mover este último; una función
  que ya hace su propio `import pkg` antes de leerlo se deja como está; y `vars(obj)` sobre
  otro objeto no hace el módulo «incierto» (sí `globals()`, `exec`, `vars()` y
  `vars(sys.modules[__name__])`). El filtro de estrellas de `parsers/usage.py` no cuenta como
  lectura el nombre del paquete que un `from .sub import *` re-expone desde su propio
  submódulo, salvo que el paquete cargue ese nombre desnudo. Límite declarado: un
  `from P import *` seguido de la lectura de `P` fuera de ese módulo.
- **Olores de diseño** (`graph/smells.py`, `ProjectFacts.smell`). Para un corte que no se puede
  reescribir, `BASE_KNOWS_SUBCLASS` (la clase base del origen la hereda una clase que el origen
  importa del destino) y `CONFIG_SNAPSHOT` (un ajuste asignado de forma plana en la fachada y
  leído al importar). Sustituyen a `NEEDS_DESIGN`, `READ_AT_IMPORT`, `MUTABLE_ATTRIBUTE` y
  `RUNTIME_ANNOTATIONS`, y el informe los agrupa en «Olores de diseño detectados».
- **`--run`** (`probe.py`). Un subproceso `python -I -B` por módulo de las marañas, antes y
  después, con las raíces de importación de la copia en `sys.path` y un tiempo máximo de 60 s
  (`PROBE_TIMEOUT_SECONDS`). Una regresión es un módulo que se importaba antes y ya no; se
  atribuye a un corte cuando el traceback pasa por un archivo que ese corte editó
  (`ProofReason.IMPORT_FAILED`, el corte pasa a `ROTO`); si no, se informa como «sin atribuir».
  Un módulo que no se importaba antes no cuenta como regresión. Es lo único de unskein que
  ejecuta código del proyecto analizado, siempre sobre la copia y solo si se pide.
- **Verificación.** Cada rechazo del reescritor y cada aceptación tienen un test; las
  aceptaciones se ejecutan con `python -I -B` (el ciclo no se importa antes y sí después);
  una comprobación de mutación desactiva cada salvaguarda y exige que algún test falle.

---

## 5. Pipeline de IA (`ai/client.py`, `ai/prompts.py`)

Principio rector: **el LLM interpreta agregados y casos destacados, nunca el
grafo completo**, y **el grafo es la verdad**: lo que el LLM diga se contrasta con
él antes de mostrarse.

```
analyze → build_context → build_messages → AIClient.generate_report → ground_report
```

### Contexto acotado (`AIContext`)

Solo nombres de módulo y métricas (nunca código fuente ni rutas): las mayores
marañas (5, con hasta 20 miembros), las mayores marañas ocultas (`hidden_tangles`, mismo
límite: acoplamiento que solo existe por imports perezosos o bajo `TYPE_CHECKING`), los
ciclos más cortos (10, con hasta 8 miembros
cada uno y su longitud real en `CycleSummary.length`), los 15 módulos con mayor
`Ca + Ce` y el recuento de warnings por código. Cada lista truncada lleva su total al
lado, para que el LLM sepa que hay más. Los ciclos se resumen porque `find_cycles`
no acota su longitud (dentro de una maraña son casi tan largos como ella); el peor
caso medido (maraña de 120 módulos, 100 ciclos, nombres de ~45 caracteres, 2000
módulos) queda por debajo de `MAX_PROMPT_CHARS` (16 000). Si aun así el mensaje no
cabe (p. ej. nombres de módulo muy largos), `build_messages` aplica `shrink_context`
en silencio (solo `DEBUG`): parte a la mitad cada lista y los miembros de cada
maraña/ciclo, sin bajar de uno y conservando los totales, hasta que cabe o ya no se
puede reducir más; en ese caso se envía en su tamaño mínimo.

### Prompt

`build_messages(context, lang)` devuelve `[system, user]`. El system lleva una
rúbrica de severidad anclada en los datos (`high`: maraña o ciclo; `medium`: módulo
en el top de `Ca + Ce` volátil del que otros dependen — inestabilidad ≥
`UNSTABLE_THRESHOLD` (0.7) y `Ca > 0` —, con `Ce` muy por encima del resto, o una maraña
oculta, que no falla al importar pero sigue acoplando; `low`: el
resto; nunca se señala un módulo solo por ser estable, porque inestabilidad baja con
muchos dependientes es sano), la regla de
copiar los nombres de módulo literalmente y la instrucción de idioma. Para los hallazgos
entre distribuciones explica que `modules` son nombres de distribución, que el arreglo de su
evidencia ya está calculado (repetirlo, no inventar otro) y que un `distribution_cycle` es
`medium` salvo que sus cortes tengan usos que rompen. El user lleva
los datos y el JSON schema de `AIReport` (dentro del prompt además de en la API:
los modelos económicos ignoran `response_format`). La serialización es
determinista.

### Cliente

`AIClient(config)` resuelve un `ModelProfile` **una sola vez**, al construirse, y
solo si la IA está activa (`--no-ai` nunca importa `litellm`):

- `temperature`: 1.0 para los modelos de razonamiento (solo aceptan 1.0), 0.2 en
  los demás. Con `litellm_proxy/…` se pregunta antes al proxy (`ai/proxy.py`):
  un `GET {api_base}/model/info` con la clave virtual como bearer, límite de 10 s,
  solo con `api_base` http(s), y se usa el `supports_reasoning` del alias. El alias
  lo elige quien administra el proxy ("GPT 5.6 Luna"), así que LiteLLM no puede
  deducir de él el modelo real; sin ese dato, un modelo de razonamiento recibía 0.2
  y fallaba con `BadRequestError`. Si el proxy no responde, no está autorizado,
  devuelve algo inesperado o no conoce el alias, decide
  `litellm.supports_reasoning(model)`, como en las llamadas directas. El fallo solo
  se registra en DEBUG con el tipo de error, nunca el mensaje (podría repetir la
  clave).
- `response_format`: la clase `AIReport` si el modelo soporta JSON schema; si no,
  `{"type": "json_object"}`.
- `timeout`: 60 s en llamadas directas; ninguno con `litellm_proxy/…` (manda el
  proxy).

`generate_report(messages)` hace **una** llamada a `litellm.completion` (reintentos
y fallback son de LiteLLM/proxy) y devuelve un `AIOutcome`: `Timeout` →
`TIMEOUT`; el resto de `litellm.LITELLM_EXCEPTION_TYPES` → `CALL_ERROR` (solo el
nombre de la clase); respuesta vacía, truncada o que no cumple el schema →
`INVALID_RESPONSE`. Cualquier otra excepción es un bug y sale con exit 3.

La validación quita los bloques `<think>…</think>`, prueba el JSON tal cual y
después el extraído (bloque cercado o del primer `{` al último `}`).

El import de LiteLLM es perezoso y endurecido: `LITELLM_LOCAL_MODEL_COST_MAP=True`
(sin descarga remota del mapa de precios), `telemetry = False` y
`suppress_debug_info = True`. Nunca se activa `set_verbose`.

### Anclaje al grafo (`ground_report`)

Cada nombre de módulo se normaliza antes de compararlo con el grafo
(`normalize_module_name`): se quitan espacios, comillas/backticks y puntos en los
extremos, y una ruta (`app/core.py`, `./app/core.py`, `app/__init__.py`,
`src/app/core.py`) o un nombre con `.py` se convierte a nombre con puntos. Un segmento
inicial `src` (raíz de fuentes) solo se quita si el nombre con él no existe en el
grafo; ningún otro segmento se adivina. Luego se eliminan de cada problema los módulos que no son nodos del grafo
(sin duplicados) y se descartan los problemas que se quedan sin ninguno;
`code_snippet` se fuerza a `None` (aún no se ofrecen sugerencias de código). `ground_report` devuelve
`GroundingResult(report, dropped_problems)`; si hubo descartes, se avisa por consola
(`WARNING`, solo el número, nunca el texto del LLM) y en el reporte.

### Seguridad

La API key nunca aparece en logs, `repr`, reporte ni errores. `WARNING` solo lleva
el tipo de fallo y la clase de la excepción; el mensaje del proveedor solo va a
`DEBUG`, con la key sustituida por `***`. Sin key de unskein, LiteLLM lee la variable
del proveedor (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, credenciales de AWS…), así que
también se sustituyen los valores de las variables cuyo nombre termina en `_API_KEY`,
`_SECRET_ACCESS_KEY`, `_ACCESS_KEY_ID` o `_SESSION_TOKEN` (`secrets_to_redact`), si
tienen al menos 8 caracteres: uno más corto es un marcador, y sustituirlo destrozaría
palabras normales del mensaje.

### Degradación

Modelo no configurado, `--no-ai` o fallo de la llamada/validación: el reporte se
genera igual. `AIStatus` (`PRESENT`, `DISABLED`, `NOT_CONFIGURED`, `FAILED`)
explica por qué la sección de IA está vacía; con `FAILED`, el `AIFailure` elige el
aviso. **Nunca** cae el comando por un fallo del LLM.

### Coste

`DEBUG` local con los tokens y el coste de `litellm.completion_cost`; no aparece
en el reporte.

---

## 5.5. Internacionalización (i18n)

Español + inglés desde v0.1, con soporte completo: CLI, reporte, y las
respuestas generadas por el LLM.

### Diccionario simple, no `gettext`

Con solo 2 idiomas, un diccionario Python es más simple de mantener y testear
que catálogos `.mo`/`gettext` (pensado para decenas de idiomas):

```python
# unskein/i18n.py
from enum import Enum

class Lang(str, Enum):
    ES = "es"
    EN = "en"

STRINGS: dict[str, dict[Lang, str]] = {
    "no_files_found": {
        Lang.ES: "No se encontraron archivos .py en '{path}'",
        Lang.EN: "No .py files found in '{path}'",
    },
    "ai_config_missing": {
        Lang.ES: "No se encontró configuración de IA, generando reporte sin sección de IA",
        Lang.EN: "No AI configuration found, generating report without AI section",
    },
    # ... resto de mensajes de CLI y reporte
}

def t(key: str, lang: Lang, **kwargs) -> str:
    return STRINGS[key][lang].format(**kwargs)
```

### Detección del idioma

Precedencia de las opciones no secretas: flag `--lang` > env var
(`UNSKEIN_LANG`) > `.unskein.toml` (`[general] lang = "es"`). Si el toml es
inválido, el idioma se decide sin él (para poder traducir ese mismo error).
Si nada está configurado, se usa `locale.getlocale()`; si no es `es*`,
**default a inglés** — más seguro para adopción OSS amplia, no asumir que
quien instala el CLI habla español.

### Impacto en el pipeline de IA

`build_messages(context, lang)` incluye el idioma como instrucción explícita
(`LANG_INSTRUCTION`) en el mensaje `system` — el LLM debe generar
`AIReport.summary` y `Problem.description` en el idioma seleccionado, no solo
el CLI/reporte. El resto del `SYSTEM_PROMPT` (rúbrica de severidad, no inventar
información, declarar insuficiencia de datos) es el mismo en ambos idiomas —
solo cambia el idioma de salida esperado, no el criterio de análisis.

## 6. Reporte (`report/markdown.py`)

Combina `AnalysisResult` (siempre presente) y `AIReport | None` en un único
string Markdown, reutilizado tanto para salida a terminal (renderizado con
`rich.markdown.Markdown`) como para archivo (`-o/--output`, escritura cruda).

Estructura del reporte:

```
# Análisis de <proyecto>
## Resumen                          (con o sin IA — nunca vacío)
## Métricas generales             (filas «Espacios de nombres», «Extensiones compiladas» y
                                    «Módulos solo stub» solo si hay alguno)
## Ciclos de dependencia
## Paquetes                         (si hay resumen por paquetes)
## Distribuciones                   (con ≥ 2 distribuciones con nombre o alguna no instalable:
                                    módulos, qué usa y ¿instalable sola?)
## Scripts                          (solo si hay scripts: por directorio de primer nivel,
                                    con recuento y paquetes que usan)
## Frontera nativa                  (solo con extensiones compiladas o stubs: prueba, Ca,
                                    usos, ¿funciona sin él? y salida desconocida)
## Módulos con mayor acoplamiento   (tabla, top 15, con nota de truncado; columna
                                    Consumidores solo si algún módulo tiene)
## Problemas señalados (IA)         (siempre presente: los problemas si hay AIReport;
                                    si no, el aviso de por qué no hay: DISABLED,
                                    NOT_CONFIGURED o FAILED)
## Advertencias del análisis        (solo si hay parse_warnings)
```

API: `render_report(context: ReportContext, lang) -> str`, con
`ReportContext(root, result, ai_report, ai_status, min_severity, ai_failure,
ai_error_type)`. `root`
nombra el reporte y hace **relativas** las rutas de los warnings.

Reglas:
- El "no hay IA" nunca es un hueco vacío ni un error crudo: `AIStatus`
  (`PRESENT`, `DISABLED` por `--no-ai`, `NOT_CONFIGURED` sin modelo — con
  cómo configurarlo —, `FAILED` si la llamada falló; el `AIFailure` elige el
  aviso) elige el aviso de la sección.
- **Warnings agrupados por `WarningCode`**: `### <título> (<n>)` con
  `MAX_WARNING_EXAMPLES` (5) ejemplos `ruta:línea — mensaje` y "…y N más".
  Con networkx: 264 star imports → 1 grupo, 5 líneas.
- Sección de ciclos: primero las **marañas** (tamaño + hasta
  `MAX_TANGLE_MEMBERS_SHOWN` = 10 miembros y "…y N más"), luego los ciclos
  como ejemplos, en bucle cerrado (`a` → `b` → `a`), con aviso si se
  truncaron. El resumen menciona la maraña mayor y la tabla de métricas
  cuenta las marañas. Tras ellos, la subsección «Acoplamiento oculto» lista las
  marañas ocultas (hasta `MAX_HIDDEN_TANGLES_SHOWN` = 10).
- Todo texto sale del catálogo `i18n` (ES/EN); un test exige que cada
  `WarningCode`, cada `ErrorKey` y cada clave tengan ambos idiomas con los
  mismos placeholders.
- `--min-severity` se aplica en esta capa (filtrando `ai_report.problems`
  antes de renderizar), no se le pide al LLM que filtre — mantiene la
  generación de IA independiente de la presentación.
- Sin lógica de negocio en las funciones de renderizado, solo formateo — la
  interpretación ya viene resuelta desde `graph/builder.py` o `AIReport`.

---

## 7. CLI (`cli.py`)

Framework: `typer` (type hints, genera `--help` automático).

Comandos: `unskein scan <path> [opciones]`, `unskein init [path]`,
`unskein config save [source]` y `unskein guide`.

`unskein init` escribe `<path>/.unskein.toml` (default `.`), o
`~/.config/unskein/config.toml` con `--user`, copiando la plantilla que viaja en
el paquete (`src/unskein/templates/unskein.toml`, leída con
`importlib.resources`). Toda clave está comentada con su valor por defecto, así
que el archivo generado no cambia nada hasta que se descomenta una línea. Si el
archivo existe no lo toca (`UnskeinError CONFIG_EXISTS`, código 1) salvo con
`--force`. Tests en `tests/unit/test_init_config.py` fijan que la plantilla
documenta todas las claves del esquema `TomlConfig`, que descomentada valida en
modo estricto y que sus valores coinciden con los defaults de `AnalysisConfig`:
un default que cambie sin actualizar la plantilla rompe la CI.

`unskein config save [source]` (grupo `config` de typer, `init_config.save_user_config`)
promueve un archivo ya probado (default `./.unskein.toml`) a
`~/.config/unskein/config.toml`. Lo valida con el mismo `read_toml_file` que el
escaneo antes de escribir nada (`ConfigError`, código 1), lo copia tal cual,
comentarios incluidos, y crea la carpeta. Origen inexistente: `CONFIG_NOT_FOUND`;
destino existente sin `--force`: `CONFIG_EXISTS`. Se escribe con modo `0600`
(abierto ya privado con `os.open`, y `chmod` para un archivo previo) porque puede
llevar `[ai] api_key`; en ese caso el CLI avisa y recomienda `UNSKEIN_API_KEY`, sin
mostrar nunca el valor. El `.unskein.toml` del proyecto se busca en la carpeta
**analizada**, no en el directorio de trabajo; el aviso de "sin modelo" del informe
nombra ambas rutas (la de usuario literal, `~/...`, para no filtrar el home).

`unskein guide [--lang]` imprime la guía de uso que viaja en el paquete
(`src/unskein/guides/guide.{es,en}.md`, con `{version}` sustituido por la versión
instalada), así que siempre describe la versión que se ejecuta. El idioma sigue
flag > `UNSKEIN_LANG` > locale (no lee `.unskein.toml`, igual que `init`). En
terminal se renderiza con rich; redirigida sale el Markdown crudo. Ambos comandos
leen sus recursos con `resources.read_package_text`. `tests/unit/test_guide.py`
exige que las dos guías nombren cada comando y cada opción larga (introspección de
los parámetros de typer), los cuatro códigos de salida y el mismo número de
secciones: una flag nueva sin documentar rompe la CI.

`unskein html [RUTA] [-o DIR] [--lang]` (`html_pages.py`, `report/markup.py`,
`report/html.py`) no analiza nada: lee los `.md` que haya directamente en la carpeta
(informes guardados con `-o`), en orden de nombre de archivo, y escribe en `RUTA/html`
(o `-o`) una página por informe y un `index.html`. El idioma del índice y de la
navegación sigue flag > `UNSKEIN_LANG` > locale (igual que `init` y `guide`); cada
informe conserva el suyo.

- `report/markup.py` entiende **solo el Markdown que emiten `report/markdown.py` y
  `report/untangle.py`** (títulos, párrafos, tablas con alineación, listas con un nivel
  de anidado y líneas de continuación, y en línea código, negrita y cursiva) y lo
  convierte en bloques (`Heading`, `Paragraph`, `Table`, `BulletList`). No es un parser
  de Markdown general y por eso no hace falta una dependencia: lo que no reconoce queda
  como texto. No hay enlaces ni HTML en el dialecto, así que un informe no puede
  introducir ninguno.
- `report/html.py` convierte los bloques en HTML. Todo texto que viene de un informe
  (nombres de módulos, rutas, lo que escribió el modelo) pasa por `html.escape`; los
  nombres de archivo de los enlaces van además codificados con `urllib.parse.quote`.
  Cada página es un documento completo con sus estilos dentro, sin scripts, fuentes ni
  imágenes, y con una `Content-Security-Policy` (`default-src 'none'`) como segunda
  barrera. Claro u oscuro con `prefers-color-scheme`; cada tabla va en un contenedor
  con desplazamiento horizontal propio.
- Índice: la tabla de cifras principales toma, de cada informe, su primera tabla si
  tiene dos columnas (las «Métricas generales» de `scan`, en cualquier idioma) y la
  pivota: una fila por informe, una columna por etiqueta en orden de aparición. Las
  cifras se copian, no se recalculan. Los planes de `untangle` no tienen esa tabla y
  solo aparecen en la lista de informes.
- Salida determinista: mismas entradas y misma versión dan los mismos bytes (sin
  fechas, saltos de línea `\n` en todas las plataformas). Errores de uso (código 1):
  carpeta inexistente, sin informes `.md`, un informe cuya página se llamaría
  `index.html`, o `-o` apuntando a un archivo.

Flags de `scan`:

| Flag | Propósito |
|---|---|
| `<path>` (posicional) | Directorio a analizar (default: `.`) |
| `--no-ai` | Omite la interpretación con IA |
| `--exclude <patrón>` | Excluir rutas adicionales (repetible) |
| `--min-severity <nivel>` | Filtrar problemas por severidad (low/medium/high) |
| `--verbose` / `-v` | Progreso detallado del análisis |
| `-o, --output <archivo>` | Guardar reporte en archivo en vez de solo imprimir |
| `--api-key` | API key vía flag (documentado como inseguro) |
| `--version` | Versión del CLI |

Orquestación en `scan.py`, separada de `typer` (testeable sin el CLI y
reutilizable como librería), en **dos fases** para que cualquier error
posterior a la config salga en el idioma configurado:

```
prepare_scan(options) -> ScanContext        # única fase que lee .unskein.toml
  load_toml_config → detect_lang → resolve_analysis_config → ai_config
  (ConfigError → el CLI lo traduce con flag > env > locale, sin el toml)
execute_scan(context) -> ScanOutcome        # = analyze_project + interpret
  1. valida que <path> es un directorio          (UnskeinError PATH_NOT_FOUND)
  2. adapter = PythonAdapter(config)             # único lenguaje en v0.1
  3. discover (excludes + tests) → sin .py       (UnskeinError NO_FILES_FOUND)
  4. adapter.parse (secuencial hasta el PR de paralelismo)
     → resolve_indirection → analyze
  5. interpret: con modelo configurado y sin --no-ai, build_context →
     build_messages → AIClient.generate_report → ground_report; el AIStatus
     final (PRESENT/DISABLED/NOT_CONFIGURED/FAILED) va al reporte
     (spinner en stderr, solo TTY, mientras responde el modelo)
```

El CLI (`cli.py`) solo parsea flags, renderiza (`rich.markdown` en terminal,
Markdown crudo UTF-8 con `-o`), muestra `--verbose` y elige el código de
salida. Ayuda en formato click clásico (`rich_markup_mode=None`): las tablas
de rich truncaban `--no-follow-symlinks` a 80 columnas.

**Entry point `run()`** (también `python -m unskein`): ejecuta la app con
`standalone_mode=False` y traduce errores de uso a **1** (click usa 2, que en
unskein significa "severidad alta"). typer 0.27 trae su propio click
vendorizado, así que solo se capturan tipos públicos de typer
(`typer.TyperException`, `typer.Abort`), nunca los de `click`. También
configura stdout/stderr con `errors="replace"`: las tuberías de Windows usan
cp1252, sin `→`, y sin esto imprimir un ciclo acababa en código 3.

Configuración (`config.py`): `load_toml_config(root)` es la única función con
E/S (lee y valida cada archivo, combina); `resolve_analysis_config(toml,
flags)` (flag > toml > default, excludes sumados) y `resolve_ai_config(toml,
env, cli_api_key)` (secretos: env > toml > flag; `None` si no hay modelo en
ninguna capa) son puras y se testean sin disco ni entorno real.

Manejo de errores: `UnskeinError` para casos de uso esperados (ruta inválida,
sin archivos Python) → mensaje limpio sin traceback. Cualquier excepción no
capturada (bug real) debe dejar el traceback visible — no tragarse errores
reales detrás de un mensaje genérico.

---

## 7.5. Logging, códigos de salida y telemetría

### Logging: `logging` estándar, consola + archivo opcional

```python
import logging

def setup_logging(verbose: bool, log_file: Path | None) -> logging.Logger:
    logger = logging.getLogger("unskein")
    logger.setLevel(logging.DEBUG if verbose else logging.INFO)
    logger.propagate = False

    console = logging.StreamHandler()
    console.setLevel(logging.DEBUG if verbose else logging.WARNING)
    console.setFormatter(logging.Formatter("%(message)s"))  # limpio en terminal
    logger.addHandler(console)

    if log_file:
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
        )
        logger.addHandler(file_handler)

    return logger
```

Consola siempre activa; archivo solo con `--log-file <ruta>` (flag nuevo,
nadie escribe a disco sin pedirlo explícitamente). **La API key nunca aparece
en ningún log, en ningún handler, en ningún nivel** — regla ya establecida
para la config de IA, sin excepción aquí tampoco.

### Códigos de salida

| Código | Significado |
|---|---|
| `0` | Análisis completado, sin problemas de severidad `high` (`--min-severity` solo filtra lo que se muestra) |
| `1` | Error de uso (ruta inválida, sin archivos `.py`, config inválida) |
| `2` | Análisis completado, con problemas de severidad `high` encontrados |
| `3` | Error interno inesperado (bug real — traceback completo visible) |

```python
app = typer.Typer(
    add_completion=False,
    epilog="Códigos de salida: 0=OK, 1=error de uso, 2=problemas de severidad alta, 3=error interno.",
)
```

El CLI determina el código según el resultado (`UnskeinError` o error de uso → 1,
`ai_report` con algún `Problem.severity == "high"` → 2, excepción no
capturada → 3 con traceback completo, éxito limpio → 0). Útil para quien
quiera scriptear `unskein` por su cuenta, aunque v0.1 no es un gate de CI
dedicado.

### Telemetría: ninguna de uso, solo rendimiento local

Cero telemetría de uso — nada sale del equipo del usuario, ni siquiera
anónimo. Declarado explícitamente en el README, sección de privacidad.

Medición de rendimiento (duración, pico de memoria) es **local y solo
informativa**, mostrada al propio usuario con `--verbose`, nunca enviada a
ningún servidor:

```python
def peak_rss_bytes() -> int:
    if sys.platform == "win32":
        return psutil.Process().memory_info().peak_wset
    import resource  # solo Unix
    max_rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return max_rss if sys.platform == "darwin" else max_rss * 1024  # Linux: KiB

def measure(fn):
    start = time.perf_counter()
    result = fn()
    duration = time.perf_counter() - start
    return result, PerformanceStats(duration, peak_rss_bytes() / (1024 * 1024))
```

**Pico real** (#9): la versión anterior leía el RSS *después* del análisis,
así que un pico de 200 MB liberado antes de terminar aparecía como 21 MB.
`psutil` solo expone el pico en Windows (`peak_wset`); en Linux/macOS la
fuente portable es `resource.ru_maxrss` (KiB en Linux, bytes en macOS), por
eso `resource` se usa **solo en la rama Unix**. Es la marca máxima de todo
el proceso (incluye el arranque, no se puede reiniciar): la cifra honesta de
cuánta memoria usó unskein. La memoria de los workers del futuro parseo
paralelo no está incluida — se decide en ese PR (p. ej. `RUSAGE_CHILDREN`).
La rama macOS no tiene runner en CI.

## Notas sobre extensión futura (no implementar en v0.1)

- **Multi-lenguaje**: el punto de selección dinámica del adapter (por
  extensión de archivo o flag `--lang`) es exactamente donde hoy está
  `adapter = PythonAdapter(config)` hardcodeado en `execute_scan`. Al agregar TS/Java,
  introducir un registro/factory ahí.
- **`tree-sitter`** se adopta recién al implementar el segundo lenguaje, no
  antes — Python usa `ast` de la stdlib en v0.1 sin necesidad de esa capa.
- **Snippets de código en recomendaciones de IA** (sin versión asignada): requiere pasarle al
  LLM fragmentos reales de código (no solo grafo/métricas), lo que aumenta
  contexto y costo, y exige decidir cómo validar que el snippet propuesto
  tiene sentido.
- **CVE y mapa de arquitectura completo**: fase 2, sin diseño aún.
- **Free-threading (`cp314t`)** como alternativa a `ProcessPoolExecutor`: solo
  cuando el ecosistema de wheels de extensiones en C (pydantic-core,
  tree-sitter) tenga soporte confiable — no antes.
- **Hash-sharding para distribución en contenedores**: ver sección 3.5. Es una
  arquitectura de concurrencia distinta (multi-nodo, cola externa) a la de
  v0.1 (proceso único, colas en memoria) — no diseñar v0.1 anticipándola.

## Versión de Python y criterio de estilo

- **Mínimo soportado: `>=3.12`. Desarrollo/CI principal: 3.14.** No se asume
  free-threading en el diseño de v0.1 (ver sección 3.5).
- **Funcional para composición entre capas, imperativo en bucles calientes.**
  El flujo `discover → parse → resolve → analyze` se escribe como composición
  de funciones puras. Dentro de cada capa, en bucles sobre miles de
  nodos/edges (`ast.walk`, métricas por módulo), usar bucles explícitos o
  comprensiones — no cadenas de `map`/`filter`/`reduce` con lambdas. En
  CPython el estilo funcional puro no reduce RAM ni mejora rendimiento por sí
  solo (esa ventaja existe en lenguajes con compilación nativa, no en un
  intérprete de bytecode).
- **Técnicas de reducción de memoria a aplicar donde corresponda:**
  generadores (`Iterator[Path]`) en vez de listas materializadas,
  `@dataclass(slots=True)` en estructuras instanciadas en masa (`ImportEdge`,
  `ModuleInfo`), `itertools` para composición sin overhead de lambdas
  anidadas.
- **Clean Code obligatorio**, con docstrings estilo Google en todo módulo,
  clase y función (privados incluidos), exigidos en CI con las reglas `D` de
  ruff. Reglas completas en `CLAUDE.md`, sección *Clean Code (obligatorio)*.

## Testing (decisión revertida: desde el inicio, no pospuesto)

Una versión anterior de este documento pospuso el diseño de tests. Se revirtió:
**testing desde el primer commit**, con `pytest` + `pytest-cov`, en CI contra
Python 3.12/3.13/3.14.

```
tests/
├── unit/
│   ├── test_python_parser.py
│   ├── test_reexport_resolution.py
│   ├── test_graph_metrics.py
│   ├── test_report_markdown.py
│   ├── test_report_markup.py     # el dialecto Markdown de los informes, en bloques
│   ├── test_report_html.py       # bloques → HTML, escapado, página e índice
│   └── test_html_pages.py        # carpeta de informes → páginas (errores, determinismo)
├── integration/
│   ├── test_cli_scan.py          # invoca `scan` end-to-end sobre fixtures reales
│   └── test_cli_html.py          # `html` sobre informes reales de las fixtures
└── fixtures/
    ├── simple_project/            # proyecto sin ciclos, caso feliz
    ├── circular_imports/           # ciclo directo A→B→A
    ├── reexport_chain/             # __init__.py con re-exports multinivel
    └── reexport_cycle/             # ciclo de re-exports (warning de profundidad)
```

Sin umbral de cobertura numérico rígido desde el día uno (incentiva tests
vacíos solo para subir el número) — se revisa como señal, no como gate
automático, hasta que el proyecto tenga más rodaje.

## Empaquetado y plantilla OSS

- Build backend: `hatchling` (estándar actual para layout `src/`).
- Versionado semver desde `0.1.0`; `CHANGELOG.md` formato *Keep a Changelog*.
- Publicación a PyPI vía **Trusted Publishing** (OIDC desde GitHub Actions,
  sin token de PyPI almacenado como secreto — misma filosofía de higiene de
  credenciales que la API key del LLM).
- Al subir una etiqueta `v*`, el workflow `release.yml` construye, publica a PyPI y, solo
  si eso funcionó, crea el Release de GitHub con la sección de esa versión del
  `CHANGELOG.md` como notas (falla si el CHANGELOG no la tiene; no toca un Release que ya
  existe). Solo ese job tiene `contents: write`.
- Plantilla estándar OSS con licencia MIT: `README.md`, `CONTRIBUTING.md`,
  `CODE_OF_CONDUCT.md` (Contributor Covenant), `SECURITY.md`,
  `.github/ISSUE_TEMPLATE/` (bug report + feature request),
  `.github/PULL_REQUEST_TEMPLATE.md`, workflows de CI/release en
  `.github/workflows/`.
