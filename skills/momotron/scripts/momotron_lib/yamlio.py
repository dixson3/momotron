"""Strict YAML loading: safe loader, duplicate keys rejected (REQ-MOMO-003.d)."""
from pathlib import Path

import yaml

from .errors import MomoError


class _StrictLoader(yaml.SafeLoader):
    pass


def _construct_mapping(loader, node, deep=False):
    seen = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in seen:
            raise MomoError(
                "duplicate-key",
                f"duplicate key {key!r} at line {key_node.start_mark.line + 1}",
            )
        seen.add(key)
    return yaml.SafeLoader.construct_mapping(loader, node, deep=deep)


_StrictLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping)


def load_yaml_text(text: str, source: str = "<string>"):
    try:
        return yaml.load(text, Loader=_StrictLoader)
    except MomoError as e:
        raise MomoError(e.code, f"{source}: {e.message}") from None
    except yaml.YAMLError as e:
        raise MomoError("yaml-error", f"{source}: {e}") from None


def load_yaml(path: Path):
    return load_yaml_text(Path(path).read_text(encoding="utf-8"), str(path))


def dump_yaml(data) -> str:
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=100)
