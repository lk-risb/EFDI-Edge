"""The docs checked against the repository: links, paths, settings, API routes, script options, English/Lithuanian twins."""
import ast
import posixpath
import re
import subprocess
from functools import cache
from pathlib import Path

ROOT = next(p for p in Path(__file__).resolve().parents if (p / "LICENSE").exists())

# --- per repository -----------------------------------------------------------------------------------------------------
API_DIRS = ()
OTHER_ROUTE_PREFIXES = ("/v1/",)          # served by the host control agent, not by FastAPI
BASES = ("compose",)          # folders that commands in the docs run from
# Paths the docs name that are not in the checkout, one reason each.
RUNTIME_PATHS = [
    "compose/.env",                    # settings file made by the installer or the operator, git-ignored
    "compose/venv",                    # Python packages, installed by the installers, git-ignored
    "compose/generated",               # protobuf bindings, built by the launcher or the first test run
]
# ALL_CAPS names in the docs that no code here reads, one reason each.
NOT_SETTINGS = {
    "CAP_SYS_TIME",                    # Linux capability, not a setting
    "EDGE_TRANSLATES_ROOTS",           # a setting of EFDI-Gateway
}
COMPOSED = {}          # prefix -> file that builds names as prefix + quoted suffix
ELSEWHERE_ROUTES = {("POST", "/api/edge-control/send")}          # routes of another repository that the docs name
# -------------------------------------------------------------------------------------------------------------------------

PATH_ROOTS = "templates|packages|build-iso|scripts|compose|transformer|docs|tools|ansible|admin|c2|clients|examples|host|tests|docker"
CODE_SUFFIXES = {".py", ".sh", ".yml", ".yaml", ".toml", ".json", ".json5", ".ts", ".tsx", ".js", ".j2", ".conf", ".ini",
                 ".env", ".example", ".service", ".timer", ".sql", ".rs", ".go", ".txt", ".cfg", ".xml", ""}
ME = Path(__file__).name


@cache
def repo_files():
    out = "".join(subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z", *args], capture_output=True, check=True).stdout.decode()
                  for args in (("-co", "--exclude-standard"), ("--recurse-submodules",)))
    return tuple(sorted(f for f in set(out.split("\0")) if f and (ROOT / f).exists()))


@cache
def repo_dirs():
    return frozenset(str(d) for f in repo_files() for d in Path(f).parents)


def secret_file(name):
    base = name.rsplit("/", 1)[-1]
    if "example" in base:
        return False
    return base.endswith((".env", ".key", ".pem", ".log")) or base.startswith(".env") or "vault" in base


@cache
def read(name):
    return (ROOT / name).read_text(encoding="utf-8", errors="replace")


@cache
def code_files():
    keep = []
    for f in repo_files():
        p = Path(f)
        if p.name == ME or p.suffix == ".md" or f.startswith("docs/") or secret_file(f):
            continue
        if (p.suffix in CODE_SUFFIXES or "example" in p.name or "Dockerfile" in p.name) and (ROOT / f).is_file() \
                and (ROOT / f).stat().st_size < 1_000_000:
            keep.append(f)
    return tuple(keep)


def docs():
    return [f for f in repo_files()
            if f.endswith(".md")
            and (f.startswith("docs/") or f.startswith(("README", "CONTRIBUTING", "SECURITY")))
            and not f.startswith(("docs/references/", "docs/superpowers/"))]


def split(text):
    """(line number, line, inside a code block) for every line; the fence lines themselves are left out."""
    fence = None
    for n, line in enumerate(text.splitlines(), 1):
        mark = re.match(r"\s*(```|~~~)", line)
        if mark and (fence is None or mark[1] == fence):
            fence = None if fence else mark[1]
            continue
        yield n, line, fence is not None


def spans(text):
    """(line number, code text) for inline code and for every line of a code block."""
    for n, line, code in split(text):
        if code:
            yield n, line
        else:
            for m in re.finditer(r"`([^`]+)`", line):
                yield n, m[1]


# a. links ----------------------------------------------------------------------------------------------------------------
def anchors(text):
    seen, out = {}, set()
    for _, line, code in split(text):
        if code:
            continue
        out.update(re.findall(r'<a\s+(?:id|name)="([^"]+)"', line))
        m = re.match(r"#{1,6}\s+(.*?)\s*#*\s*$", line)
        if not m:
            continue
        title = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", m[1])
        title = re.sub(r"<[^>`]+>(?=([^`]*`[^`]*`)*[^`]*$)", "", title).replace("`", "").replace("*", "")
        slug = re.sub(r"[^\w\- ]", "", title.strip().lower()).replace(" ", "-")
        k = seen.get(slug, 0)
        seen[slug] = k + 1
        out.add(f"{slug}-{k}" if k else slug)
    return out


def check_links(doc, text, exists, anchors_of):
    errors = []
    for n, line, code in split(text):
        if code:
            continue
        for target in re.findall(r"\]\(\s*<?([^)\s>]+)>?[^)]*\)", re.sub(r"`[^`]*`", "``", line)):
            if re.match(r"[a-z][a-z0-9+.-]*:", target, re.I):
                continue
            path, _, anchor = target.partition("#")
            dest = posixpath.normpath(posixpath.join(posixpath.dirname(doc), path)) if path else doc
            if not exists(dest):
                errors.append(f"{doc}:{n}: missing file {target}")
            elif anchor and dest.endswith(".md") and anchor not in anchors_of(dest):
                errors.append(f"{doc}:{n}: missing anchor {target}")
    return errors


# b. paths ----------------------------------------------------------------------------------------------------------------
PATH = re.compile(rf"(?<![\w./~}}>$*-])(?:\./)?((?:{PATH_ROOTS})/[\w.*?<>{{}},$/\[\]-]*)")


def braces(path):
    m = re.search(r"(?<!\$)\{([^{}]*,[^{}]*)\}", path)
    if not m:
        return [path]
    return [x for part in m[1].split(",") for x in braces(path[:m.start()] + part + path[m.end():])]


def check_paths(doc, text, exists, runtime):
    errors = []
    base = posixpath.dirname(doc)
    for n, code in spans(text):
        for raw in PATH.findall(code):
            for path in braces(raw.rstrip(".,:;")):
                path = re.sub(r"<[^>]*>|\$\{[^}]*\}|\$\w+|\{[^}]*\}|\[[^\]]*\]|[<>{}$]+", "*", path).rstrip("/")
                if any(path == r or path.startswith(r.rstrip("/") + "/") for r in runtime):
                    continue
                if not exists(path) and not (base and exists(f"{base}/{path}")):
                    errors.append(f"{doc}:{n}: missing path {raw}")
    return errors


def path_exists(path):
    if any(c in path for c in "*?"):
        pattern = re.escape(path).replace(r"\*", "[^/]*").replace(r"\?", "[^/]")
        return any(re.fullmatch(pattern, f) for f in (*repo_files(), *repo_dirs()))
    # a path may be written from the root or from one of the folders the commands run in
    return any(c in repo_dirs() or c in repo_files() for c in [path] + [f"{d}/{path}" for d in BASES])


# c. settings -------------------------------------------------------------------------------------------------------------
VAR = re.compile(r"(?:export\s+)?\$?\{?([A-Z][A-Z0-9<>*]*(?:_[A-Z0-9<>*{}]*)+)\}?(?:=.*)?$")


@cache
def known_names():
    # not tests (a test may assert that a setting is gone) and not comment lines, except in example settings files
    names = {t for f in code_files() if "tests/" not in f and not f.endswith("COMMIT_MSG.txt")
             for t in re.findall(r"[A-Z](?:[A-Z0-9_]|<N>)*", read(f) if "example" in f else strip_comments(read(f)))}
    for prefix, source in COMPOSED.items():          # names the code builds as prefix + quoted suffix
        names |= {prefix + t for t in re.findall(r"""["']([A-Z][A-Z0-9_]+)["']""", read(source))}
        names |= {t[len(prefix):] for t in names if t.startswith(prefix)}          # and the short form in a `PREFIX_*` list
    return frozenset(names)


def check_env(doc, text, names, allowed):
    errors = []
    for n, line, code in split(text):
        if code:
            continue
        for span in re.findall(r"`([^`]+)`", line):
            m = VAR.match(span.strip())
            if not m or "_" not in m[1] or m[1] in allowed:
                continue
            name = m[1].rstrip("_")
            if re.search(r"[<>*{}]|_$", m[1]):
                pattern = re.sub(r"<[^>]*>|\{[^}]*\}|\*", "[A-Z0-9_<>]*", m[1])
                found = any(re.fullmatch(pattern, x) or (m[1].endswith("_") and x.startswith(m[1])) for x in names)
            else:
                found = name in names
            if not found:
                errors.append(f"{doc}:{n}: no code or example file names {m[1]}")
    return errors


# d. API routes -----------------------------------------------------------------------------------------------------------
VERBS = "GET|POST|PUT|DELETE|PATCH|WS"
ROUTE = re.compile(rf"\b((?:{VERBS})(?:/(?:{VERBS}))*)\s+(/[\w/{{}}<>.*:$-]*)")


def norm(path):
    path = re.sub(r"\{[^}]*\}|<[^>]*>|(?<=/):\w+|\$\{?\w+\}?", "{}", path.split("?")[0])
    return path.rstrip("/.:") or "/"


def routes_of(sources):
    """{(VERB, path)} from FastAPI decorators; sources = [python text]."""
    out, includes = [], {}
    for source in sources:
        tree = ast.parse(source)
        prefixes = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call) \
                    and getattr(node.value.func, "id", getattr(node.value.func, "attr", "")) == "APIRouter":
                prefix = next((k.value.value for k in node.value.keywords if k.arg == "prefix"), "")
                prefixes.update({t.id: prefix for t in node.targets if isinstance(t, ast.Name)})
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "include_router" and node.args:
                for k in node.keywords:
                    if k.arg == "prefix" and isinstance(node.args[0], ast.Name):
                        includes[node.args[0].id] = k.value.value
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for dec in node.decorator_list:
                if not (isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute) and dec.args
                        and isinstance(dec.func.value, ast.Name) and isinstance(dec.args[0], ast.Constant)):
                    continue
                verb = dec.func.attr.upper()
                verbs = [verb] if verb in VERBS.split("|") else ["WS"] if verb == "WEBSOCKET" else []
                if verb == "API_ROUTE":
                    verbs = [e.value for k in dec.keywords if k.arg == "methods" for e in k.value.elts]
                name = dec.func.value.id
                out += [(v, name, prefixes.get(name, ""), dec.args[0].value) for v in verbs]
    return {(v, norm(includes.get(name, "") + prefix + path)) for v, name, prefix, path in out}


def check_routes(doc, text, routes, other):
    errors = []
    for n, line, code in split(text):
        for piece in [line] if code else re.findall(r"`([^`]+)`", line):
            for verbs, path in ROUTE.findall(piece):
                path = norm(path)
                for verb in verbs.split("/"):
                    if (verb, path) in routes or (verb, path) in ELSEWHERE_ROUTES or other(path):
                        continue
                    if path.endswith("*") and any(v == verb and p.startswith(path.rstrip("*")) for v, p in routes):
                        continue
                    errors.append(f"{doc}:{n}: no route {verb} {path}")
    return errors


@cache
def api_routes():
    return routes_of([read(f) for f in code_files()
                      if f.endswith(".py") and f.startswith(API_DIRS) and "/tests/" not in f]) if API_DIRS else set()


def other_route(path):
    """Routes that no FastAPI app serves (the host control agent): the literal path must be in that code."""
    if not path.startswith(OTHER_ROUTE_PREFIXES):
        return False
    literal = path.split("{}")[0].rstrip("/")
    return any(literal in read(f) for f in code_files())


# e. script options -------------------------------------------------------------------------------------------------------
def strip_comments(text):
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def handled(option, script):
    """True when the script compares, matches in a case arm or declares the option; usage text does not count."""
    o = re.escape(option) + r"(?![\w-])"
    q = r"""["']?"""
    patterns = (rf"(?:^|\bin|;;)\s*(?:\(\s*)?(?:{q}[\w*=-]+{q}\s*\|\s*)*{q}{o}(?:=\*)?{q}\s*(?:\|[^)\n]*)?\)",   # case arm
                rf"(?:==|=|!=|=~)\s*{q}{o}",                                                        # test
                rf"{q}{o}{q}\s*(?:==|=|!=|\bin\b)",
                rf"""add_argument\([^)]*["']{o}["']""",
                rf"""(?:\bin\s*[\(\[\{{]|\bin\s+(?:sys\.)?argv|index\()[^\n]*["']{o}["']""",
                rf"""["']{o}["']\s+(?:not\s+)?in\b""",
                rf"""\bfor\s+\w+\s+in\s[^\n;]*{o}""",
                rf"(?:grep|\[\[)[^\n]*{o}")
    return any(re.search(p, script, re.M) for p in patterns)


def check_options(doc, text, find_script):
    errors = []
    joined = re.sub(r"\\\n\s*", " ", text)
    for n, code in spans(joined):
        for part in re.split(r"\||&&|;|\s#\s", code):
            words = part.split()
            for i, word in enumerate(words):
                if not re.search(r"\.(sh|py)$", word):
                    continue
                script = find_script(word)
                if script is None:
                    continue
                for arg in words[i + 1:]:
                    if re.search(r"\.(sh|py)$", arg):
                        break
                    m = re.match(r"\[?(--[a-z][\w-]*)", arg)
                    if m and not handled(m[1], script):
                        errors.append(f"{doc}:{n}: {word} does not handle {m[1]}")
    return errors


def find_script(word):
    word = re.sub(r"^\./", "", word)
    hits = [f for f in code_files() if f == word] or \
           [f for f in code_files() if f.endswith("/" + word.split("/")[-1]) and f.endswith(word.lstrip("./"))]
    if not hits and "/" not in word:
        hits = [f for f in code_files() if Path(f).name == word]
    if not hits:
        return None
    text = strip_comments(read(hits[0]))
    for sourced in re.findall(r"(_[\w-]+\.sh)", text):
        for f in code_files():
            if Path(f).name == sourced:
                text += "\n" + strip_comments(read(f))
    return text


# f. twins ----------------------------------------------------------------------------------------------------------------
def shape(text):
    lines = list(split(text))
    fences = sum(1 for line in text.splitlines() if re.match(r"\s*(```|~~~)", line)) // 2
    return (sum(1 for _, x, c in lines if not c and re.match(r"#{1,6}\s", x)), fences,
            sum(1 for _, x, c in lines if not c and x.lstrip().startswith("|")))


def pairs(files):
    """Twins: docs/NN-*.md by number, and X.md with X-LT.md."""
    groups = {}
    for f in files:
        m = re.match(r"docs/(\d+)-[^/]*\.md$", f)
        if m:
            groups.setdefault(f"docs/{m[1]}", []).append(f)
        elif f.endswith("-LT.md"):
            groups.setdefault(f[:-6], []).append(f)
        elif f[:-3] + "-LT.md" in files:
            groups.setdefault(f[:-3], []).append(f)
    return groups


def check_twins(files, text_of):
    errors = []
    for key, group in sorted(pairs(files).items()):
        if len(group) != 2:
            errors.append(f"{key}: expected an English and a Lithuanian file, found {group}")
            continue
        a, b = (shape(text_of(f)) for f in group)
        if a != b:
            errors.append(f"{group[0]} / {group[1]}: (headings, code blocks, table rows) {a} != {b}")
    return errors


def report(errors):
    assert not errors, f"{len(errors)} errors\n" + "\n".join(errors)


def each(check, *args):
    assert docs(), "no documents found"
    report([e for doc in docs() for e in check(doc, read(doc), *args)])


# the checkers see a planted error ----------------------------------------------------------------------------------------
def test_link_checker():
    text = "# Ąžuolo A/B `x_y`\n[a](#ąžuolo-ab-x_y) [b](gone.md) [c](#nope)\n```\n[d](not-checked)\n```\n"
    errors = check_links("docs/a.md", text, lambda p: p == "docs/a.md", lambda p: anchors(text))
    assert [e.split(": ", 1)[1] for e in errors] == ["missing file gone.md", "missing anchor #nope"]


def test_path_checker():
    have = {"scripts/a.sh", "docs"}
    text = "`scripts/a.sh` `scripts/gone.sh` `compose/out/x` EFDI-Edge/scripts/z `/srv/scripts/z`\n```\n./scripts/b.sh\n```\n"
    errors = check_paths("README.md", text, have.__contains__, ["compose/out"])
    assert [e.split()[-1] for e in errors] == ["scripts/gone.sh", "scripts/b.sh"]


def test_env_checker():
    text = "`A_B=1` `GONE_VAR` `CAT<N>_PORT` `ZZ<N>_PORT`"
    errors = check_env("x.md", text, {"A_B", "CAT48_PORT"}, ())
    assert [e.split()[-1] for e in errors] == ["GONE_VAR", "ZZ<N>_PORT"]


def test_route_checker():
    routes = routes_of(['r = APIRouter(prefix="/api/x")\n@r.get("/{name}")\ndef f(name): pass\n'])
    text = "`GET /api/x/<id>` `GET/PUT /api/x/{n}` `POST /api/gone`"
    errors = check_routes("x.md", text, routes, lambda p: False)
    assert [e.split(": no route ")[1] for e in errors] == ["PUT /api/x/{}", "POST /api/gone"]


def test_option_checker():
    script = strip_comments('# --commented\ncase $1 in\n  --yes|-y) ;;\nesac\necho "usage: --usage-only"\n')
    text = "```\nscripts/u.sh --yes \\\n  --commented --usage-only | grep --x\n```\n"
    errors = check_options("x.md", text, lambda w: script)
    assert [e.split()[-1] for e in errors] == ["--commented", "--usage-only"]


def test_twin_checker():
    files = ["docs/01-a.md", "docs/01-b.md", "docs/02-a.md"]
    errors = check_twins(files, {"docs/01-a.md": "# a\n", "docs/01-b.md": "# a\n## b\n"}.get)
    assert len(errors) == 2


# the documents -----------------------------------------------------------------------------------------------------------
def test_links():
    def exists(path):
        return path in repo_files() or path in repo_dirs()

    def anchors_of(path):
        return anchors(read(path))

    each(check_links, exists, anchors_of)


def test_paths():
    each(check_paths, path_exists, RUNTIME_PATHS)


def test_settings():
    assert set(COMPOSED.values()) <= set(code_files())
    each(check_env, known_names(), NOT_SETTINGS)


def test_api_routes():
    assert bool(api_routes()) == bool(API_DIRS)
    each(check_routes, api_routes(), other_route)


def test_script_options():
    each(check_options, find_script)


def test_twins():
    report(check_twins(docs(), read))
