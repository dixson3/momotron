"""Strict plan/process schemas and YAML loading (REQ-MOMO-003.d)."""
import json

import pytest
from conftest import SKILL
from helpers import plan_doc, process_doc
from momotron_lib import schema
from momotron_lib.errors import MomoError
from momotron_lib.yamlio import load_yaml_text

pytestmark = pytest.mark.req("REQ-MOMO-003")


def test_valid_documents_pass():
    schema.validate_plan(plan_doc(), "plan.yaml")
    schema.validate_process(process_doc(), "process.yaml")


@pytest.mark.parametrize("mutate,needle", [
    (lambda d: d.update(extra=1), "extra: unknown key"),
    (lambda d: d.pop("objective"), "objective: required key missing"),
    (lambda d: d.update(schema_version=2), "schema_version: expected 1"),
    (lambda d: d["steps"].append(dict(d["steps"][0])), "duplicate step id"),
    (lambda d: d["steps"][0].update(depends_on=["ghost"]), "unknown step 'ghost'"),
    (lambda d: d["steps"][0].update(type="loop"), "type: expected one of"),
    (lambda d: d["steps"][0].pop("executor"), "task step requires an executor"),
    (lambda d: d["steps"][0].update(description_asset="../escape.md"), "bundle-relative"),
    (lambda d: d["steps"][0].update(epic="nope"), "unknown epic"),
    (lambda d: d["steps"][0].update(rework={"max_cycles": 99}), "between 1 and 20"),
    (lambda d: d["steps"][0]["executor"].update(kind="shell"), "executor kind"),
    (lambda d: d.update(id="9bad"), "invalid identifier"),
])
def test_plan_rejections(mutate, needle):
    doc = plan_doc()
    mutate(doc)
    with pytest.raises(MomoError) as ei:
        schema.validate_plan(doc, "plan.yaml")
    assert needle in ei.value.message and ei.value.message.startswith("plan.yaml:")


@pytest.mark.parametrize("mutate,needle", [
    (lambda d: d["nodes"].append({"id": "x", "type": "parallel"}), "type: expected one of"),
    (lambda d: d["nodes"].append({"id": "g", "type": "gateway"}), "finite non-empty"),
    (lambda d: d["nodes"].append({"id": "g", "type": "gateway", "outcomes": ["a"], "default": "b"}),
     "default must be one of"),
    (lambda d: d["nodes"].append({"id": "t", "type": "task"}), "requires an executor"),
    (lambda d: d["nodes"].append({"id": "s", "type": "subprocess"}), "requires 'process'"),
    (lambda d: d["edges"].append({"from": "a", "to": "b", "weight": 1}), "weight: unknown key"),
])
def test_process_rejections(mutate, needle):
    doc = process_doc()
    mutate(doc)
    with pytest.raises(MomoError) as ei:
        schema.validate_process(doc, "process.yaml")
    assert needle in ei.value.message


def test_duplicate_yaml_keys_rejected():
    with pytest.raises(MomoError, match="duplicate key 'id' at line 2"):
        load_yaml_text("id: a\nid: b\n", "plan.yaml")


def test_yaml_safe_loader_rejects_python_tags():
    with pytest.raises(MomoError, match="yaml-error|could not determine"):
        load_yaml_text("x: !!python/object/apply:os.system ['true']\n", "p.yaml")


def test_typed_params():
    declared = {"q": {"type": "string", "required": True}, "n": {"type": "integer", "default": 3}}
    assert schema.check_params(declared, {"q": "why"}, "s") == {"q": "why", "n": 3}
    with pytest.raises(MomoError, match="required parameter missing"):
        schema.check_params(declared, {}, "s")
    with pytest.raises(MomoError, match="expected integer"):
        schema.check_params(declared, {"q": "x", "n": True}, "s")
    with pytest.raises(MomoError, match="unknown parameter"):
        schema.check_params(declared, {"q": "x", "z": 1}, "s")


def test_exported_json_schemas_are_current():
    for name, doc in schema.json_schema_exports().items():
        assert json.loads((SKILL / "schemas" / name).read_text()) == doc, name
