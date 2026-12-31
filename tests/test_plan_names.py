"""Validation, formatting and seed matching for opt-in naming."""

import pytest
from momotron_lib import plan_names
from momotron_lib.errors import MomoError

pytestmark = pytest.mark.req("REQ-MOMO-030")


@pytest.mark.parametrize(
    ("template", "width", "expected"),
    [
        ("mplan-{seq}-{hash}-{name}", 3, "mplan-007-j9ab0-work.4-item-23"),
        ("{name}._{hash}-{seq}", 4, "work.4-item-23._j9ab0-0007"),
        ("p-{seq}{hash}-{name}", 2, "p-07j9ab0-work.4-item-23"),
        ("p{hash}{seq}{name}", 2, "pj9ab007work.4-item-23"),
    ],
)
def test_plan_name_round_trips(template, width, expected):
    naming = plan_names.PlanNameTemplate(template, width)
    assert naming.format(7, "j9ab0", "work.4-item-23") == expected
    assert naming.match_seed(expected) == 7


def test_matcher_requires_complete_alias_and_escapes_literals():
    naming = plan_names.PlanNameTemplate("build.{seq}-{hash}-{name}", 3)
    for unrelated in (
        "prefix-build.001-abc12-x",
        "buildX001-abc12-x",
        "build.01-abc12-x",
        "build.001-ABC12-x",
        "build.001-ab12-x",
        "build.001-aabc12-x",
        "build.001-abc12-9x",
        "build.001-abc12-x\n",
    ):
        assert naming.match_seed(unrelated) is None


def test_sequence_width_is_a_minimum():
    naming = plan_names.PlanNameTemplate("mplan-{seq}-{hash}-{name}", 3)
    assert naming.match_seed("mplan-999-abc12-x") == 999
    assert naming.format(1000, "abc12", "x") == "mplan-1000-abc12-x"
    assert naming.match_seed("mplan-1000-abc12-x") == 1000


def test_candidate_draws_five_independent_characters_each_time(monkeypatch):
    naming = plan_names.PlanNameTemplate("mplan-{seq}-{hash}-{name}", 3)
    selections = iter("z03a9r62np")
    alphabets = []

    def choose(alphabet):
        alphabets.append(alphabet)
        return next(selections)

    monkeypatch.setattr(plan_names.secrets, "choice", choose)
    assert naming.candidate(1, "x") == "mplan-001-z03a9-x"
    assert naming.candidate(2, "x") == "mplan-002-r62np-x"
    assert alphabets == ["abcdefghijklmnopqrstuvwxyz0123456789"] * 10


@pytest.mark.parametrize(
    "template",
    [
        "mplan-{seq}-{seq}-{hash}-{name}",
        "mplan-{seq}-{hash}",
        "mplan-{seq}-{hash}-{other}",
        "mplan-{seq:03d}-{hash}-{name}",
        "mplan-{seq}-{hash}-{name!r}",
        "mplan-{seq}-{hash}-{name.__class__}",
        "mplan-{{seq}}-{hash}-{name}",
        "outer/mplan-{seq}-{hash}-{name}",
        "outer\\mplan-{seq}-{hash}-{name}",
        "a:{seq}-{hash}-{name}",
        "a {seq}-{hash}-{name}",
        "é-{seq}-{hash}-{name}",
        "mplan-{seq}-{hash}-{name}\n",
        "9-{seq}-{hash}-{name}",
        "{seq}-{hash}-{name}",
        "{hash}-{seq}-{name}",
        "x-{name}{seq}-{hash}",
        "x-{name}7{seq}-{hash}",
        "x-{seq}{hash}a{name}",
        "x" * 57 + "{seq}{hash}{name}",
    ],
)
def test_invalid_plan_name_templates(template):
    with pytest.raises(ValueError):
        plan_names.PlanNameTemplate(template, 3)


@pytest.mark.parametrize("name", ["9x", "_x", "../x", "x/y", "éx", "x\n", "x" * 64])
def test_requested_name_must_be_a_plan_alias(name):
    naming = plan_names.PlanNameTemplate("mplan-{seq}-{hash}-{name}", 3)
    with pytest.raises(MomoError, match="plan name"):
        naming.format(1, "abc12", name)


@pytest.mark.parametrize("suffix", ["ab12", "aabc12", "ABC12", "ab-12", "áb123"])
def test_suffix_must_be_five_lowercase_letters_or_digits(suffix):
    naming = plan_names.PlanNameTemplate("mplan-{seq}-{hash}-{name}", 3)
    with pytest.raises(MomoError, match="plan suffix"):
        naming.format(1, suffix, "x")


def test_generated_name_must_fit_without_truncation():
    naming = plan_names.PlanNameTemplate("mplan-{seq}-{hash}-{name}", 3)
    name = "x" * (plan_names.PLAN_NAME_LIMIT - len("mplan-999-abc12-"))
    identifier = naming.format(999, "abc12", name)
    assert identifier == "mplan-999-abc12-" + name
    assert len(identifier) == 63
    assert naming.match_seed(identifier) == 999
    with pytest.raises(MomoError, match="generated plan name"):
        naming.candidate(999, name + "x")
    with pytest.raises(MomoError, match="generated plan name"):
        naming.candidate(1000, name)
    assert naming.match_seed(identifier + "x") is None
