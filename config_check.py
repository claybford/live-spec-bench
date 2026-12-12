#!/usr/bin/env python3
"""Check a rendered OpenCode config against its tracked template.

The only permitted difference is the injected Fireworks API key.  This
function never prints config values, so a stale or malformed config cannot
leak the key into the run log.
"""

import copy
import json
import sys

KEY_PATH = ("provider", "fireworks-ai", "options", "apiKey")
PLACEHOLDER = "__FIREWORKS_API_KEY__"
MASK = "<injected>"


class ConfigError(Exception):
    pass


def _load(path):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except OSError as exc:
        raise ConfigError(f"{path}: cannot read ({exc.strerror})") from None
    except json.JSONDecodeError as exc:
        raise ConfigError(
            f"{path}: invalid JSON at line {exc.lineno} column {exc.colno}"
        ) from None


def _normalize(document, path):
    normalized = copy.deepcopy(document)
    node = normalized
    for part in KEY_PATH[:-1]:
        if not isinstance(node, dict) or part not in node:
            raise ConfigError(f"{path}: missing {'.'.join(KEY_PATH)}")
        node = node[part]
    if not isinstance(node, dict) or KEY_PATH[-1] not in node:
        raise ConfigError(f"{path}: missing {'.'.join(KEY_PATH)}")
    if not isinstance(node[KEY_PATH[-1]], str):
        raise ConfigError(f"{path}: {'.'.join(KEY_PATH)} is not a string")
    node[KEY_PATH[-1]] = MASK
    return normalized


def _canonical(document):
    return json.dumps(
        document, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )


def check(rendered_path, template_path):
    """Raise ConfigError unless the rendered config is its template plus one key."""
    rendered = _load(rendered_path)
    template = _load(template_path)
    rendered_key = rendered
    for part in KEY_PATH:
        if not isinstance(rendered_key, dict) or part not in rendered_key:
            raise ConfigError(f"{rendered_path}: missing {'.'.join(KEY_PATH)}")
        rendered_key = rendered_key[part]
    if rendered_key == PLACEHOLDER:
        raise ConfigError(
            f"{rendered_path}: {'.'.join(KEY_PATH)} is still the template placeholder"
        )
    if _canonical(_normalize(rendered, rendered_path)) != _canonical(
        _normalize(template, template_path)
    ):
        raise ConfigError(
            f"{rendered_path}: differs from {template_path} outside "
            f"{'.'.join(KEY_PATH)}; re-render it from the template"
        )


def main(argv):
    if len(argv) != 3:
        print("usage: config_check.py RENDERED TEMPLATE", file=sys.stderr)
        return 2
    try:
        check(argv[1], argv[2])
    except ConfigError as exc:
        print(f"config_check: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
