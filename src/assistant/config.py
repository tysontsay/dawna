"""Config loading: config/default_config.json overlaid with config/settings.json.

default_config.json is committed and holds every known key. settings.json is
gitignored and holds only local overrides (machine-specific GPU UUID, mic
choice, etc.) so they never get committed by accident.
"""

import copy
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PATH = ROOT / "config" / "default_config.json"
USER_PATH = ROOT / "config" / "settings.json"


def _merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def load_config() -> dict:
    with open(DEFAULT_PATH, encoding="utf-8") as f:
        cfg = json.load(f)
    if USER_PATH.exists():
        with open(USER_PATH, encoding="utf-8") as f:
            cfg = _merge(cfg, json.load(f))
    return cfg
