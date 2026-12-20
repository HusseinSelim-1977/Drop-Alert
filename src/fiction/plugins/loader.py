"""Plugin discovery.

Discovery only imports modules when explicitly asked. Import errors are
returned as per-candidate failures so one broken plugin cannot stop the rest.
"""

from __future__ import annotations

from dataclasses import dataclass
from importlib import import_module, metadata

from fiction.core.exceptions import PluginError
from fiction.plugins.contracts import Plugin

ENTRY_POINT_GROUP = "fiction.plugins"


@dataclass(frozen=True, slots=True)
class DiscoveryResult:
    """Outcome of one discovery pass."""

    plugins: tuple[Plugin, ...] = ()
    errors: tuple[str, ...] = ()


def _extract(module_name: str) -> Plugin:
    module = import_module(module_name)
    plugin = getattr(module, "PLUGIN", None)
    if plugin is None:
        factory = getattr(module, "create_plugin", None)
        plugin = factory() if callable(factory) else None
    if not isinstance(plugin, Plugin):
        raise PluginError(f"{module_name!r} does not expose a Plugin as PLUGIN or create_plugin()")
    return plugin


def discover_modules(module_names: tuple[str, ...]) -> DiscoveryResult:
    """Import each candidate module and extract its plugin."""
    plugins: list[Plugin] = []
    errors: list[str] = []
    for module_name in module_names:
        try:
            plugins.append(_extract(module_name))
        except Exception as exc:  # isolation boundary: report, keep going
            errors.append(f"{module_name}: {type(exc).__name__}: {exc}")
    return DiscoveryResult(tuple(plugins), tuple(errors))


def discover_entry_points(group: str = ENTRY_POINT_GROUP) -> DiscoveryResult:
    """Load plugins advertised through installed package entry points."""
    plugins: list[Plugin] = []
    errors: list[str] = []
    try:
        entries = metadata.entry_points(group=group)
    except Exception as exc:  # isolation boundary: metadata backend failure
        return DiscoveryResult((), (f"entry points: {type(exc).__name__}: {exc}",))
    for entry in entries:
        try:
            loaded = entry.load()
            if not isinstance(loaded, Plugin) and callable(loaded):
                loaded = loaded()
            if not isinstance(loaded, Plugin):
                raise PluginError(f"{entry.name!r} is not a Plugin")
            plugins.append(loaded)
        except Exception as exc:  # isolation boundary: one bad entry point
            errors.append(f"{entry.name}: {type(exc).__name__}: {exc}")
    return DiscoveryResult(tuple(plugins), tuple(errors))
