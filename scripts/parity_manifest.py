"""Check parity_manifest.toml against the installed Stingray and the renderer.

Every public Stingray class, function and method must map to how the app
reaches it directly or through an independent workflow, or say why it is not
user-facing. The check fails on an unmapped symbol, an unknown status, a route
the renderer does not define, an exposed symbol the backend never references,
a planned function or class the backend already imports, and, on the
manifest's target release, a manifest entry Stingray no longer defines.

Run it directly for a summary; ``--suggest`` prints manifest lines for the
symbols that are not mapped yet, and ``--suggest-used`` lists planned methods
whose names the backend calls, for review: a method name alone cannot be tied
to the class that defines it.
"""

import argparse
import ast
import importlib
import inspect
from pathlib import Path
import pkgutil
import re
import sys
import tomllib

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "parity_manifest.toml"
ROUTER = ROOT / "src/App.tsx"
BACKEND = ROOT / "python-backend"

ROUTED_KINDS = ("page", "panel", "option", "export")
#: Backend folders that are not application source. A local frozen build
#: bundles all of Stingray under dist/, which would satisfy every
#: "the backend never uses" check.
SKIPPED_BACKEND_PARTS = frozenset({"tests", "dist", "build", "__pycache__"})
SKIPPED_MODULE_PARTS = ("tests", "conftest", "version")
PLANNED = re.compile(r"phase-[3-9]")
# These public callables are locally defined without tqdm and bound directly
# to tqdm.tqdm when that optional dependency is available. The manifest
# inventories their Stingray paths in both cases, not the tqdm class API.
PROGRESS_ALIAS_PATHS = frozenset({
    "stingray.pulse.accelsearch.show_progress",
    "stingray.utils.show_progress",
})


def _public_module_names(package):
    for info in pkgutil.walk_packages(package.__path__, package.__name__ + "."):
        parts = info.name.split(".")[1:]
        if any(
            part.startswith(("_", "test")) or part in SKIPPED_MODULE_PARTS
            for part in parts
        ):
            continue
        yield info.name


def _public_methods(module_name, cls):
    for name, member in vars(cls).items():
        if name.startswith("_") or isinstance(member, property):
            continue
        if isinstance(member, (staticmethod, classmethod)):
            member = member.__func__
        if callable(member) and getattr(member, "__module__", None) == module_name:
            yield name


def public_symbols(package=None):
    """Map each public symbol's defining path to "class", "function" or "method".

    A symbol is keyed where it is defined, so a method inherited unchanged by a
    subclass appears once, under its defining class. The conditional progress
    aliases retain their callable Stingray paths when backed by optional tqdm.
    """
    if package is None:
        package = importlib.import_module("stingray")
    symbols = {}
    for module_name in _public_module_names(package):
        module = importlib.import_module(module_name)
        for name, value in vars(module).items():
            path = f"{module_name}.{name}"
            if (
                path in PROGRESS_ALIAS_PATHS
                and callable(value)
                and value is getattr(sys.modules.get("tqdm"), "tqdm", None)
            ):
                symbols[path] = "function"
                continue
            if (
                name.startswith("_")
                or getattr(value, "__module__", None) != module_name
            ):
                continue
            if inspect.isclass(value):
                path = f"{module_name}.{value.__qualname__}"
                symbols[path] = "class"
                for method in _public_methods(module_name, value):
                    symbols[f"{path}.{method}"] = "method"
            elif callable(value):
                symbols[f"{module_name}.{name}"] = "function"
    return symbols


def load_manifest(path=MANIFEST):
    """Return (settings, symbols, older_releases, newer_releases) from the file."""
    with open(path, "rb") as handle:
        manifest = tomllib.load(handle)
    return (
        manifest["manifest"],
        manifest["symbols"],
        manifest.get("older_releases", {}),
        manifest.get("newer_releases", {}),
    )


def renderer_routes(router_source):
    """The HashRouter paths that App.tsx declares, without a leading slash."""
    return {
        path.strip("/")
        for path in re.findall(r"\bpath:\s*'([^']*)'", router_source)
        if path not in ("*", "/")
    }


def _backend_files(backend=BACKEND):
    for path in sorted(backend.rglob("*.py")):
        if not SKIPPED_BACKEND_PARTS & set(path.relative_to(backend).parts):
            yield path


def _source_usage(source, filename, names, calls):
    tree = ast.parse(source, filename=filename)
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.alias):
            names.add(node.name.rsplit(".", 1)[-1])
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            calls.setdefault(node.func.attr, []).append((filename, node.lineno))


def backend_usage(backend=BACKEND):
    """Executable identifiers and attribute calls, without comments or strings.

    Same-named methods on unrelated classes still need human review.
    """
    names, calls = set(), {}
    for path in _backend_files(backend):
        relative = path.relative_to(backend).as_posix()
        _source_usage(path.read_text(encoding="utf-8"), relative, names, calls)
    return names, calls


def _referenced_names(tree):
    """Dotted stingray names a module imports or reaches through a module alias."""
    aliases, names = {}, set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.ImportFrom)
            and (node.module or "").split(".")[0] == "stingray"
        ):
            for alias in node.names:
                full = f"{node.module}.{alias.name}"
                names.add(full)
                aliases[alias.asname or alias.name] = full
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] == "stingray":
                    aliases[alias.asname or "stingray"] = (
                        alias.name if alias.asname else "stingray"
                    )
    for node in ast.walk(tree):
        if not isinstance(node, ast.Attribute):
            continue
        chain, current = [], node
        while isinstance(current, ast.Attribute):
            chain.append(current.attr)
            current = current.value
        if isinstance(current, ast.Name) and current.id in aliases:
            names.add(".".join([aliases[current.id], *reversed(chain)]))
    return names


def backend_references(installed, backend=BACKEND):
    """Installed functions and classes the backend imports or names explicitly.

    A name imported from the package itself (``from stingray import
    Lightcurve``) resolves to the one function or class defined with that name.
    Submodules can share a name with a public function, as in bexvar.
    Methods are not included: a call such as ``.rebin(`` cannot be tied to the
    class that defines it without running the code.
    """
    package = importlib.import_module("stingray")
    reachable = {
        name: kind for name, kind in installed.items() if kind in ("class", "function")
    }
    by_name = {}
    for symbol in reachable:
        by_name.setdefault(symbol.rsplit(".", 1)[1], []).append(symbol)
    found = set()
    for path in _backend_files(backend):
        for name in _referenced_names(ast.parse(path.read_text(encoding="utf-8"))):
            parts = name.split(".")
            for end in range(len(parts), 1, -1):
                prefix = ".".join(parts[:end])
                if prefix in reachable:
                    found.add(prefix)
                    break
                if (
                    end == 2
                    and len(by_name.get(parts[1], [])) == 1
                    and not inspect.ismodule(getattr(package, parts[1], None))
                ):
                    found.add(by_name[parts[1]][0])
                    break
    return found


def workflow_functions(backend=BACKEND):
    """Qualified application functions, excluding comments and local names."""
    functions = set()
    for path in _backend_files(backend):
        module = ".".join(path.relative_to(backend).with_suffix("").parts)
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                functions.add(f"{module}.{node.name}")
    return functions


def parse_status(status):
    """Split a manifest value into (kind, detail); kind is None when invalid."""
    kind, separator, detail = status.partition(":")
    if not separator or not detail.strip():
        return None, status
    if kind in ROUTED_KINDS or kind == "not-exposed":
        return kind, detail.strip()
    if kind == "workflow" and re.fullmatch(
        r"[a-z0-9_/-]+@services\.[a-zA-Z_]\w*\.[a-zA-Z_]\w*", detail
    ):
        return kind, detail
    if kind == "planned" and PLANNED.fullmatch(detail):
        return kind, detail
    return None, status


def check(
    installed,
    manifest,
    routes,
    backend_source,
    installed_version,
    backend_references=frozenset(),
    workflows=frozenset(),
):
    """Return a list of human-readable problems; empty means the manifest holds."""
    if isinstance(backend_source, str):
        names = set()
        _source_usage(backend_source, "<backend>", names, {})
    else:
        names = backend_source
    settings, symbols, older, newer = manifest
    mapped = {**older, **newer, **symbols}
    problems = []
    for first, second, duplicates in (
        ("symbols", "older_releases", set(symbols) & set(older)),
        ("symbols", "newer_releases", set(symbols) & set(newer)),
        ("older_releases", "newer_releases", set(older) & set(newer)),
    ):
        for symbol in sorted(duplicates):
            problems.append(f"duplicate: {symbol} is in both [{first}] and [{second}]")
    for symbol in sorted(set(installed) - set(mapped)):
        problems.append(f"unmapped: {symbol} ({installed[symbol]})")
    if installed_version == settings["target_stingray"]:
        for symbol in sorted(set(symbols) - set(installed)):
            problems.append(
                f"stale: {symbol} is not defined by Stingray {installed_version}; "
                "remove it or move it to [older_releases]"
            )
        for symbol in sorted(set(newer) & set(installed)):
            problems.append(
                f"released: {symbol} is defined by Stingray {installed_version}; "
                "move it from [newer_releases] to [symbols]"
            )
    for symbol, status in sorted(mapped.items()):
        kind, detail = parse_status(status)
        if kind is None:
            problems.append(f"invalid status for {symbol}: {status!r}")
        elif (
            kind == "planned"
            and symbol in backend_references
            and installed.get(symbol)
            in (
                "class",
                "function",
            )
        ):
            problems.append(
                f"planned but used: {symbol} is imported by the backend; map it to the "
                "route that reaches it, or to 'not-exposed:' with the internal use and "
                "the planned feature"
            )
        elif kind == "workflow":
            route, function = detail.split("@")
            if route not in routes:
                problems.append(f"unknown route for {symbol}: {route!r}")
            if function not in workflows:
                problems.append(f"missing implementation for {symbol}: {function}")
            if symbol in backend_references:
                problems.append(
                    f"{symbol} is directly imported. Document its direct use."
                )
        elif kind in ROUTED_KINDS:
            if detail not in routes:
                problems.append(f"unknown route for {symbol}: {detail!r}")
            leaf = symbol.rsplit(".", 1)[-1]
            if leaf not in names:
                problems.append(
                    f"{symbol} is mapped to {status!r} but the backend never uses {leaf}"
                )
    return problems


def run_check():
    import stingray

    manifest = load_manifest()
    routes = renderer_routes(ROUTER.read_text(encoding="utf-8"))
    installed = public_symbols(stingray)
    problems = check(
        installed,
        manifest,
        routes,
        backend_usage()[0],
        stingray.__version__,
        backend_references(installed),
        workflows=workflow_functions(),
    )
    return (
        stingray.__version__,
        installed,
        {**manifest[2], **manifest[3], **manifest[1]},
        problems,
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--suggest", action="store_true", help="print lines for unmapped symbols"
    )
    parser.add_argument(
        "--suggest-used",
        action="store_true",
        help="list planned methods whose names the backend calls, for review",
    )
    args = parser.parse_args()
    version, installed, mapped, problems = run_check()
    if args.suggest:
        for symbol in sorted(set(installed) - set(mapped)):
            print(f'"{symbol}" = "planned:phase-9"')
        return 0
    if args.suggest_used:
        _, calls = backend_usage()
        for symbol, status in sorted(mapped.items()):
            leaf = symbol.rsplit(".", 1)[-1]
            if (
                installed.get(symbol) == "method"
                and parse_status(status)[0] == "planned"
                and leaf in calls
            ):
                filename, line = min(calls[leaf])
                print(
                    f"{symbol} = {status!r}  ({len(calls[leaf])} calls named .{leaf}, "
                    f"first at {filename}:{line}, verify receiver)"
                )
        return 0
    counts = {}
    for status in mapped.values():
        kind = parse_status(status)[0] or "invalid"
        counts[kind] = counts.get(kind, 0) + 1
    print(
        f"Stingray {version}: {len(installed)} public symbols, {len(mapped)} manifest entries"
    )
    print(", ".join(f"{kind} {count}" for kind, count in sorted(counts.items())))
    if problems:
        print(*problems, sep="\n", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
