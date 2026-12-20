"""Configuration loading for JSON and a small, dependency-free YAML subset."""

from __future__ import annotations

import copy
import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fiction.core.exceptions import ConfigurationError

_INT_RE = re.compile(r"^[+-]?\d+$")
_FLOAT_RE = re.compile(r"^[+-]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?$")
_TRUE_VALUES = {"true", "yes", "on"}
_FALSE_VALUES = {"false", "no", "off"}
_NULL_VALUES = {"null", "~"}
_SECTIONS = ("runtime", "logging", "monitoring", "storage", "security")
_MISSING = object()


def _strip_comment(line: str) -> str:
    """Remove a YAML comment, ignoring ``#`` inside quoted strings."""
    quote: str | None = None
    escaped = False
    result: list[str] = []
    for char in line:
        if escaped:
            result.append(char)
            escaped = False
            continue
        if quote == '"' and char == "\\":
            result.append(char)
            escaped = True
            continue
        if quote is None and char in ("'", '"'):
            quote = char
            result.append(char)
            continue
        if quote is not None and char == quote:
            quote = None
            result.append(char)
            continue
        if quote is None and char == "#":
            break
        result.append(char)
    return "".join(result).rstrip()


def _split_top_level(text: str) -> list[str]:
    """Split comma-separated values while respecting quotes and brackets."""
    parts: list[str] = []
    start = 0
    quote: str | None = None
    escaped = False
    depth = 0
    for index, char in enumerate(text):
        if escaped:
            escaped = False
            continue
        if quote == '"' and char == "\\":
            escaped = True
            continue
        if quote is not None:
            if char == quote:
                quote = None
            continue
        if char in ("'", '"'):
            quote = char
        elif char in "[{":
            depth += 1
        elif char in "]}":
            depth = max(0, depth - 1)
        elif char == "," and depth == 0:
            parts.append(text[start:index].strip())
            start = index + 1
    parts.append(text[start:].strip())
    return [part for part in parts if part != ""]


def _split_mapping_entry(text: str) -> tuple[str, str] | None:
    """Split ``key: value`` on the first top-level colon."""
    quote: str | None = None
    escaped = False
    depth = 0
    for index, char in enumerate(text):
        if escaped:
            escaped = False
            continue
        if quote == '"' and char == "\\":
            escaped = True
            continue
        if quote is not None:
            if char == quote:
                quote = None
            continue
        if char in ("'", '"'):
            quote = char
        elif char in "[{":
            depth += 1
        elif char in "]}":
            depth = max(0, depth - 1)
        elif char == ":" and depth == 0 and (
            index + 1 == len(text) or text[index + 1] in " \t"
        ):
            return text[:index].strip(), text[index + 1 :].strip()
    return None


def _parse_key(text: str) -> str:
    key = text.strip()
    if len(key) >= 2 and key[0] == key[-1] and key[0] in ("'", '"'):
        return key[1:-1]
    return key


def _parse_scalar(text: str) -> Any:
    """Parse a YAML scalar, inline list, or inline mapping."""
    text = text.strip()
    if text == "":
        return None
    if text.startswith("[") and text.endswith("]"):
        inner = text[1:-1].strip()
        return [] if inner == "" else [_parse_scalar(part) for part in _split_top_level(inner)]
    if text.startswith("{") and text.endswith("}"):
        inner = text[1:-1].strip()
        mapping: dict[str, Any] = {}
        if inner == "":
            return mapping
        for part in _split_top_level(inner):
            entry = _split_mapping_entry(part)
            if entry is None:
                raise ConfigurationError(f"invalid inline mapping entry: {part!r}")
            key, value = entry
            mapping[_parse_key(key)] = _parse_scalar(value)
        return mapping
    if len(text) >= 2 and text[0] == text[-1] == "'":
        return text[1:-1].replace("''", "'")
    if len(text) >= 2 and text[0] == text[-1] == '"':
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return text[1:-1]
    lowered = text.lower()
    if lowered in _NULL_VALUES:
        return None
    if lowered in _TRUE_VALUES:
        return True
    if lowered in _FALSE_VALUES:
        return False
    if _INT_RE.match(text):
        try:
            return int(text)
        except ValueError:
            pass
    if _FLOAT_RE.match(text):
        try:
            return float(text)
        except ValueError:
            pass
    return text


class _YamlSubsetParser:
    """Parser for the small YAML subset used by fiction configuration."""

    def __init__(self, text: str) -> None:
        self._lines: list[tuple[int, str, int]] = []
        for line_number, raw in enumerate(text.splitlines(), start=1):
            leading = raw[: len(raw) - len(raw.lstrip(" \t"))]
            if "\t" in leading:
                raise ConfigurationError(
                    f"tabs are not allowed for indentation (line {line_number})"
                )
            cleaned = _strip_comment(raw)
            if not cleaned.strip():
                continue
            content = cleaned.strip()
            if content in ("---", "..."):
                continue
            indent = len(cleaned) - len(cleaned.lstrip(" "))
            self._lines.append((indent, content, line_number))

    def parse(self) -> Any:
        if not self._lines:
            return {}
        value, index = self._parse_block(0, self._lines[0][0])
        if index != len(self._lines):
            _, _, line_number = self._lines[index]
            raise ConfigurationError(f"unexpected content at line {line_number}")
        return value

    def _parse_block(self, index: int, indent: int) -> tuple[Any, int]:
        actual_indent, content, line_number = self._lines[index]
        if actual_indent != indent:
            raise ConfigurationError(f"unexpected indentation at line {line_number}")
        if content == "-" or content.startswith("- "):
            return self._parse_list(index, indent)
        return self._parse_mapping(index, indent)

    def _parse_mapping(self, index: int, indent: int) -> tuple[dict[str, Any], int]:
        mapping: dict[str, Any] = {}
        while index < len(self._lines):
            actual_indent, content, line_number = self._lines[index]
            if actual_indent < indent:
                break
            if actual_indent > indent:
                raise ConfigurationError(f"unexpected indentation at line {line_number}")
            if content == "-" or content.startswith("- "):
                raise ConfigurationError(f"unexpected list item at line {line_number}")
            entry = _split_mapping_entry(content)
            if entry is None:
                raise ConfigurationError(f"expected 'key: value' at line {line_number}")
            key, value_text = entry
            if key == "":
                raise ConfigurationError(f"empty mapping key at line {line_number}")
            index += 1
            if value_text == "":
                if index < len(self._lines) and self._lines[index][0] > indent:
                    value, index = self._parse_block(index, self._lines[index][0])
                else:
                    value = None
            else:
                value = _parse_scalar(value_text)
            mapping[_parse_key(key)] = value
        return mapping, index

    def _parse_list(self, index: int, indent: int) -> tuple[list[Any], int]:
        items: list[Any] = []
        while index < len(self._lines):
            actual_indent, content, line_number = self._lines[index]
            if actual_indent < indent:
                break
            if actual_indent > indent:
                raise ConfigurationError(f"unexpected indentation at line {line_number}")
            if not (content == "-" or content.startswith("- ")):
                break
            rest = content[1:].strip()
            index += 1
            if rest == "":
                if index < len(self._lines) and self._lines[index][0] > indent:
                    value, index = self._parse_block(index, self._lines[index][0])
                else:
                    value = None
            else:
                entry = _split_mapping_entry(rest)
                if entry is not None and not rest.startswith(("[", "{")):
                    key, value_text = entry
                    item: dict[str, Any] = {}
                    if value_text == "":
                        if index < len(self._lines) and self._lines[index][0] > indent:
                            value, index = self._parse_block(index, self._lines[index][0])
                        else:
                            value = None
                    else:
                        value = _parse_scalar(value_text)
                    item[_parse_key(key)] = value
                    if index < len(self._lines) and self._lines[index][0] > indent:
                        extra, index = self._parse_mapping(index, self._lines[index][0])
                        item.update(extra)
                    value = item
                else:
                    value = _parse_scalar(rest)
            items.append(value)
        return items, index


def _load_json(text: str, path: Path) -> Any:
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise ConfigurationError(f"invalid JSON in {path}: {exc}") from exc


def _load_yaml(text: str, path: Path) -> Any:
    try:
        return _YamlSubsetParser(text).parse()
    except ConfigurationError as exc:
        raise ConfigurationError(f"invalid YAML in {path}: {exc}") from exc


def _deep_merge(base: Mapping[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    merged: dict[str, Any] = dict(base)
    for key, value in override.items():
        existing = merged.get(key)
        if isinstance(value, Mapping) and isinstance(existing, Mapping):
            merged[key] = _deep_merge(existing, value)
        else:
            merged[key] = value
    return merged


@dataclass
class FictionConfig:
    """Nested, plain-dictionary application configuration."""

    runtime: dict[str, Any] = field(default_factory=dict)
    logging: dict[str, Any] = field(default_factory=dict)
    monitoring: dict[str, Any] = field(default_factory=dict)
    storage: dict[str, Any] = field(default_factory=dict)
    security: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def load(cls, path: str | None = None) -> FictionConfig:
        """Load configuration from JSON or YAML, then apply env overrides."""
        resolved = Path(path).expanduser() if path is not None else None
        if resolved is None:
            env_path = os.environ.get("FICTION_CONFIG")
            if env_path:
                resolved = Path(env_path).expanduser()
        if resolved is None:
            for candidate in (
                Path("config/fiction.yaml"),
                Path("config/fiction.yml"),
                Path("config/fiction.json"),
                Path("config/default.yaml"),
                Path("config/default.yml"),
                Path("config/default.json"),
            ):
                if candidate.is_file():
                    resolved = candidate
                    break
        data: Any = {}
        if resolved is not None:
            if not resolved.is_file():
                raise ConfigurationError(f"configuration file not found: {resolved}")
            try:
                text = resolved.read_text(encoding="utf-8")
            except OSError as exc:
                raise ConfigurationError(f"cannot read configuration file {resolved}: {exc}") from exc
            suffix = resolved.suffix.lower()
            if suffix == ".json":
                data = _load_json(text, resolved)
            elif suffix in (".yaml", ".yml"):
                data = _load_yaml(text, resolved)
            else:
                raise ConfigurationError(
                    f"unsupported configuration extension {suffix!r}: {resolved}"
                )
        config = cls.from_dict(data)
        config.apply_env()
        return config

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> FictionConfig:
        """Build configuration from an already-parsed mapping."""
        if data is None:
            data = {}
        if not isinstance(data, Mapping):
            raise ConfigurationError("configuration root must be a mapping")
        config = cls()
        for key, value in data.items():
            if not isinstance(key, str) or not key:
                raise ConfigurationError("configuration keys must be non-empty strings")
            if value is None:
                value = {}
            if not isinstance(value, Mapping):
                raise ConfigurationError(f"configuration section {key!r} must be a mapping")
            if key in _SECTIONS:
                setattr(config, key, _deep_merge(getattr(config, key), value))
            elif hasattr(cls, key):
                raise ConfigurationError(f"reserved configuration section name: {key!r}")
            else:
                setattr(config, key, dict(value))
        return config

    def apply_env(self, environ: Mapping[str, str] | None = None) -> FictionConfig:
        """Apply ``FICTION_<SECTION>_<KEY>`` environment overrides in place."""
        env = os.environ if environ is None else environ
        prefix = "FICTION_"
        for env_key, raw_value in env.items():
            if not env_key.startswith(prefix):
                continue
            remainder = env_key[len(prefix) :]
            if "_" not in remainder:
                continue
            section_name, key_path = remainder.split("_", 1)
            section = section_name.lower()
            section_value = self.__dict__.get(section)
            if not isinstance(section_value, dict):
                continue
            parts = [part.lower() for part in key_path.split("__") if part]
            if not parts:
                continue
            target = section_value
            for part in parts[:-1]:
                child = target.get(part)
                if not isinstance(child, dict):
                    child = {}
                    target[part] = child
                target = child
            target[parts[-1]] = _parse_scalar(raw_value)
        return self

    def get(self, dotted_path: str, default: Any = None) -> Any:
        """Read a value by dotted path, returning ``default`` when absent."""
        if not isinstance(dotted_path, str):
            raise TypeError("dotted_path must be a string")
        current: Any = self
        for part in dotted_path.split("."):
            if isinstance(current, FictionConfig):
                current = getattr(current, part, _MISSING)
            elif isinstance(current, Mapping):
                current = current.get(part, _MISSING)
            else:
                return default
            if current is _MISSING:
                return default
        return current

    def as_dict(self) -> dict[str, Any]:
        """Return the configuration as an independent plain mapping."""
        return {
            key: copy.deepcopy(value)
            for key, value in self.__dict__.items()
            if isinstance(value, dict)
        }
