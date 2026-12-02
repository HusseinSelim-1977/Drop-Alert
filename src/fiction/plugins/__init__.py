"""Plugin contracts, validation, discovery and lifecycle management."""

from fiction.plugins.contracts import Plugin, PluginContext
from fiction.plugins.loader import DiscoveryResult, discover_entry_points, discover_modules
from fiction.plugins.manager import LoadReport, PluginManager, PluginRecord, PluginState
from fiction.plugins.manifest import PluginManifest

__all__ = [
    "DiscoveryResult",
    "LoadReport",
    "Plugin",
    "PluginContext",
    "PluginManager",
    "PluginManifest",
    "PluginRecord",
    "PluginState",
    "discover_entry_points",
    "discover_modules",
]
