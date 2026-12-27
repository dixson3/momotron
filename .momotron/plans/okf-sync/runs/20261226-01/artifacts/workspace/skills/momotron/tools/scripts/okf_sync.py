# /// script
# requires-python = ">=3.12,<3.15"
# dependencies = ["PyYAML==6.0.5"]
# ///
# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""Private, offline metadata parser. No filesystem or repository operations."""

import json
import math
import sys
from datetime import date

import yaml


def require(condition):
    if not condition:
        raise ValueError("unsafe frontmatter")


def inspect(node, raw, depth=0):
    require(depth <= 24 and node.start_mark.index < node.end_mark.index)
    start, end = node.start_mark.index, node.end_mark.index
    span = dict(start=start, end=end, flow=bool(getattr(node, "flow_style", False)))
    if isinstance(node, yaml.MappingNode):
        values, children = {}, {}
        for k, v in node.value:
            require(
                isinstance(k, yaml.ScalarNode) and k.tag == "tag:yaml.org,2002:str" and k.value not in values
            )
            values[k.value], children[k.value] = inspect(v, raw, depth + 1)
            children[k.value]["key"] = k.start_mark.index
        return values, dict(span, fields=children)
    if isinstance(node, yaml.SequenceNode):
        entries = [inspect(child, raw, depth + 1) for child in node.value]
        return [item[0] for item in entries], dict(span, items=[item[1] for item in entries])
    require(
        isinstance(node, yaml.ScalarNode)
        and node.tag.rsplit(":", 1)[-1] in ("str", "null", "bool", "int", "float", "timestamp")
    )
    return node.value, span


def check_value(value, depth=0):
    require(depth <= 24)
    if isinstance(value, dict):
        for key, item in value.items():
            require(isinstance(key, str))
            check_value(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            check_value(item, depth + 1)
    elif isinstance(value, float):
        require(math.isfinite(value))
    else:
        require(value is None or isinstance(value, (str, int, bool, date)))


def parse(raw):
    require(isinstance(raw, str) and len(raw.encode()) <= 65536)
    tokens = list(yaml.scan(raw, Loader=yaml.SafeLoader))
    require(
        len(tokens) <= 12000
        and not any(
            isinstance(
                t,
                (
                    yaml.tokens.AliasToken,
                    yaml.tokens.AnchorToken,
                    yaml.tokens.TagToken,
                    yaml.tokens.DirectiveToken,
                ),
            )
            for t in tokens
        )
    )
    node = yaml.compose(raw, Loader=yaml.SafeLoader)
    require(isinstance(node, yaml.MappingNode) and not node.flow_style)
    literal, span = inspect(node, raw)
    values = yaml.safe_load(raw)
    check_value(values)
    return dict(values=values, literal=literal, spans=span["fields"])


if __name__ == "__main__":
    try:
        if sys.argv[1:] != ["parse"]:
            raise ValueError("unsupported operation")
        raw = sys.stdin.buffer.read((2 << 20) + 1)
        require(len(raw) <= 2 << 20)
        docs = json.loads(raw)
        require(isinstance(docs, list) and len(docs) <= 128)
        result = [parse(doc) for doc in docs]
        sys.stdout.write(
            json.dumps(result, default=lambda d: d.isoformat(), allow_nan=False, separators=(",", ":"))
        )
    except (ValueError, TypeError, yaml.YAMLError, RecursionError, OverflowError, MemoryError):
        raise SystemExit("Invalid sync input") from None
