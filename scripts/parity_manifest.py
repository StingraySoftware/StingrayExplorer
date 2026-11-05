"""Check parity_manifest.toml against the installed Stingray and the renderer.

Every public Stingray class, function and method must map to how the app
reaches it (a page, panel, option or export route) or say why it is not
user-facing. The check fails on an unmapped symbol, an unknown status, a route
the renderer does not define, an exposed symbol the backend never references,
and, on the manifest's target release, a manifest entry Stingray no longer
defines.

Run it directly for a summary; ``--suggest`` prints manifest lines for the
symbols that are not mapped yet.
"""

import argparse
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
SKIPPED_MODULE_PARTS = ("tests", "conftest", "version")
PLANNED = re.compile(r"phase-[3-9]")


def _public_module_names(package):
    for info in pkgutil.walk_packages(package.__path__, package.__name__ + "."):
        parts = info.name.split(".")[1:]
        if any(
            part.startswith(("_", "test")) or part in SKIPPED_MODULE_PARTS for part in parts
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
    subclass appears once, under the class that defines it.
    """
    if package is None:
        package = importlib.import_module("stingray")
    symbols = {}
    for module_name in _public_module_names(package):
        module = importlib.import_module(module_name)
        for name, value in vars(module).items():
            if name.startswith("_") or getattr(value, "__module__", None) != module_name:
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
    """Return (settings, symbols, older_releases) from the manifest file."""
    with open(path, "rb") as handle:
        manifest = tomllib.load(handle)
    return manifest["manifest"], manifest["symbols"], manifest.get("older_releases", {})


def renderer_routes(router_source):
    """The HashRouter paths that App.tsx declares, without a leading slash."""
    return {
        path.strip("/")
        for path in re.findall(r"\bpath:\s*'([^']*)'", router_source)
        if path not in ("*", "/")
    }


def _backend_source(backend=BACKEND):
    return "\n".join(
        path.read_text(encoding="utf-8")
        for path in sorted(backend.rglob("*.py"))
        if "tests" not in path.relative_to(backend).parts
    )


def parse_status(status):
    """Split a manifest value into (kind, detail); kind is None when invalid."""
    kind, separator, detail = status.partition(":")
    if not separator or not detail.strip():
        return None, status
    if kind in ROUTED_KINDS or kind == "not-exposed":
        return kind, detail.strip()
    if kind == "planned" and PLANNED.fullmatch(detail):
        return kind, detail
    return None, status


def check(installed, manifest, routes, backend_source, installed_version):
    """Return a list of human-readable problems; empty means the manifest holds."""
    settings, symbols, older = manifest
    mapped = {**older, **symbols}
    problems = []
    for symbol in sorted(set(symbols) & set(older)):
        problems.append(f"duplicate: {symbol} is in both [symbols] and [older_releases]")
    for symbol in sorted(set(installed) - set(mapped)):
        problems.append(f"unmapped: {symbol} ({installed[symbol]})")
    if installed_version == settings["target_stingray"]:
        for symbol in sorted(set(symbols) - set(installed)):
            problems.append(
                f"stale: {symbol} is not defined by Stingray {installed_version}; "
                "remove it or move it to [older_releases]"
            )
    for symbol, status in sorted(mapped.items()):
        kind, detail = parse_status(status)
        if kind is None:
            problems.append(f"invalid status for {symbol}: {status!r}")
        elif kind in ROUTED_KINDS:
            if detail not in routes:
                problems.append(f"unknown route for {symbol}: {detail!r}")
            leaf = symbol.rsplit(".", 1)[-1]
            if not re.search(rf"\b{re.escape(leaf)}\b", backend_source):
                problems.append(f"{symbol} is mapped to {status!r} but the backend never uses {leaf}")
    return problems


def run_check():
    import stingray

    manifest = load_manifest()
    routes = renderer_routes(ROUTER.read_text(encoding="utf-8"))
    installed = public_symbols(stingray)
    problems = check(installed, manifest, routes, _backend_source(), stingray.__version__)
    return stingray.__version__, installed, {**manifest[2], **manifest[1]}, problems


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--suggest", action="store_true", help="print lines for unmapped symbols")
    args = parser.parse_args()
    version, installed, mapped, problems = run_check()
    if args.suggest:
        for symbol in sorted(set(installed) - set(mapped)):
            print(f'"{symbol}" = "planned:phase-9"')
        return 0
    counts = {}
    for status in mapped.values():
        kind = parse_status(status)[0] or "invalid"
        counts[kind] = counts.get(kind, 0) + 1
    print(f"Stingray {version}: {len(installed)} public symbols, {len(mapped)} manifest entries")
    print(", ".join(f"{kind} {count}" for kind, count in sorted(counts.items())))
    if problems:
        print(*problems, sep="\n", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
