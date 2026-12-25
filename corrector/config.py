import math
import os
import re
import tomllib
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

from corrector.spell import GENERIC_PROTECTED, normalize_protected_terms

DEFAULT_HOST = "http://127.0.0.1:11434"
DEFAULT_MODEL = "qwen3:1.7b"
DEFAULT_TIMEOUT = 10.0
DEFAULT_KEEP_ALIVE: str | int = "5m"
DEFAULT_PASTE_KEY_EVDEV = 47
_EVDEV_KEY_MAX = 767


def config_dir() -> Path:
    raw = os.environ.get("XDG_CONFIG_HOME")
    base = Path(raw) if raw and Path(raw).is_absolute() else Path.home() / ".config"
    return base / "keyboard-autocorrect"


def validate_timeout(value) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        raise ValueError("timeout must be a positive number")
    return float(value)


def validate_host(value) -> str:
    if not isinstance(value, str) or not value or any(c.isspace() or ord(c) < 32 for c in value):
        raise ValueError("host must be an http(s) URL")
    parsed = urllib.parse.urlsplit(value)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("host must be an http(s) URL")
    return value


def validate_model(value) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("model must be a non-empty string")
    return value


def validate_paste_key_evdev(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not (1 <= value <= _EVDEV_KEY_MAX):
        raise ValueError(f"paste_key_evdev must be an int between 1 and {_EVDEV_KEY_MAX}")
    return value


def _validate_keep_alive(value) -> str | int:
    if isinstance(value, bool):
        raise ValueError("keep_alive must be a string or int")
    if isinstance(value, int):
        if value < -1:
            raise ValueError("keep_alive must be >= -1")
        return value
    if isinstance(value, str):
        cleaned = value.strip()
        if cleaned:
            return cleaned
    raise ValueError("keep_alive must be a string or int")


def parse_keep_alive(raw: str) -> str | int:
    if not isinstance(raw, str):
        raise ValueError("keep_alive must be a non-empty string or int >= -1")
    cleaned = raw.strip()
    if not cleaned:
        raise ValueError("keep_alive must be a non-empty string or int >= -1")
    if re.fullmatch(r"-?[0-9]+", cleaned):
        value = int(cleaned)
        if value < -1:
            raise ValueError("keep_alive must be >= -1")
        return value
    return cleaned


def resolve_per_line(cfg_per_line: bool, cli_per_line: bool | None, paragraphs: bool) -> bool:
    if paragraphs:
        return False
    return cfg_per_line if cli_per_line is None else cli_per_line


@dataclass(frozen=True)
class Config:
    host: str = DEFAULT_HOST
    model: str = DEFAULT_MODEL
    timeout: float = DEFAULT_TIMEOUT
    keep_alive: str | int = DEFAULT_KEEP_ALIVE
    use_hints: bool = True
    per_line: bool = True
    preview: bool = True
    paste_key_evdev: int = DEFAULT_PASTE_KEY_EVDEV
    protected_terms: frozenset[str] = GENERIC_PROTECTED


def load_config(
    config_path: str | Path | None = None, *, no_user_config: bool = False
) -> Config:
    if no_user_config:
        return Config()
    explicit = config_path is not None
    path = Path(config_path) if explicit else config_dir() / "config.toml"
    if explicit and path.is_dir():
        raise IsADirectoryError(str(path))
    if explicit and not path.is_file():
        raise FileNotFoundError(str(path))
    data: dict = {}
    if path.is_file():
        with path.open("rb") as fh:
            data = tomllib.load(fh)
    allowed = {
        "host", "model", "timeout", "keep_alive",
        "use_hints", "per_line", "preview", "paste_key_evdev", "extra_protected",
    }
    unknown = set(data) - allowed
    if unknown:
        raise ValueError(f"unknown config keys: {sorted(unknown)}")
    kwargs: dict = {}
    if "host" in data:
        kwargs["host"] = validate_host(data["host"])
    if "model" in data:
        kwargs["model"] = validate_model(data["model"])
    if "timeout" in data:
        kwargs["timeout"] = validate_timeout(data["timeout"])
    if "keep_alive" in data:
        kwargs["keep_alive"] = _validate_keep_alive(data["keep_alive"])
    if "paste_key_evdev" in data:
        kwargs["paste_key_evdev"] = validate_paste_key_evdev(data["paste_key_evdev"])
    for key in ("use_hints", "per_line", "preview"):
        if key in data:
            if not isinstance(data[key], bool):
                raise ValueError(f"{key} must be a boolean")
            kwargs[key] = data[key]
    extra: frozenset[str] = frozenset()
    if "extra_protected" in data:
        raw_extra = data["extra_protected"]
        if not isinstance(raw_extra, list) or not all(
            isinstance(item, str) for item in raw_extra
        ):
            raise ValueError("extra_protected must be a list of strings")
        extra = normalize_protected_terms(raw_extra)
    dictionary_terms: frozenset[str] = frozenset()
    dict_path = path.parent / "dictionary.txt"
    if dict_path.is_file():
        lines = [
            line
            for line in dict_path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        dictionary_terms = normalize_protected_terms(lines)
    kwargs["protected_terms"] = frozenset(GENERIC_PROTECTED | extra | dictionary_terms)
    return Config(**kwargs)
