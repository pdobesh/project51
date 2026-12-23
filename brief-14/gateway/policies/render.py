"""Render the Cedar policy templates the way Terraform's templatefile does (Brief 14, PLAN.md A8, D7, D8).

    python -m gateway.policies.render --check    exit 1 if a golden file differs
    python -m gateway.policies.render --write    rewrite the golden files

The templates in this folder hold Cedar text and placeholders, and no other template syntax:

    ${account_id}      the lab's account
    ${gateway_arn}     the ARN of the gateway rl-data-tools (exactly once per template)
    ${public_metrics}  the public metrics of the semantic file, as the inside of a Cedar set: "a", "b"
    ${all_metrics}     every metric, public and internal, in the same form
    ${dimensions}      every dimension of the semantic file, in the same form
    ${max_rows}        limits.max_rows of the semantic file

The three lists and max_rows come from semantic/rl_semantic.yaml, so the policy and the compiler read
the same file (brief: "enforce allowed values in the policy and again in the compiler"). Terraform
builds the same strings: join(", ", formatlist("\"%s\"", sort(names))) over yamldecode of the file.
Both renders are compared with the golden files in gateway/tests/rendered/, for account 111122223333
and a fixed gateway ARN; a change of a template or of the semantic file changes a golden file in the
same pull request, where it is reviewed.

What these policies decide, and what they cannot (ADR 0004 has the long form):
  - who may call which tool: the principal's role;
  - which metrics: public for rl-data-agent, every metric for rl-data-eval;
  - that every dimension is a known one, and that limit is from 1 to max_rows;
  - that only rl-data-eval may call run_sql (arm F). The statement itself is a text to Cedar: the guard of the
    function reads it (gateway/functions/sql/guard.py).
Cedar sees the typed arguments only. It cannot tell whether a dimension is allowed for the metric that
was asked (it has no map from one argument to another here), cannot read the keys of `filters`, and
cannot compare dates. Those are the compiler's checks.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

from semantic import model as semantic_model
from semantic.model import Model

TEMPLATES = Path(__file__).resolve().parent
RENDERED = TEMPLATES.parent / "tests" / "rendered"
SUFFIX = ".cedar.tftpl"

PLACEHOLDER = re.compile(r"\$\{([a-z_]+)\}")
REQUIRED = frozenset({"account_id", "gateway_arn"})
OPTIONAL = frozenset({"public_metrics", "all_metrics", "dimensions", "max_rows"})
NAME = re.compile(r"[a-z][a-z0-9_]*")

TEST_ACCOUNT = "111122223333"
TEST_GATEWAY_ARN = f"arn:aws:bedrock-agentcore:eu-north-1:{TEST_ACCOUNT}:gateway/rl-data-tools-abcdefghij"


def policy_names() -> list[str]:
    return sorted(path.name[: -len(SUFFIX)] for path in TEMPLATES.glob(f"*{SUFFIX}"))


def template(name: str) -> str:
    return (TEMPLATES / f"{name}{SUFFIX}").read_text(encoding="utf-8")


def cedar_set(names: list[str]) -> str:
    """The inside of a Cedar set of strings. A name is lower-case letters, digits and underscores, so it
    needs no escaping; anything else is refused instead of escaped."""
    for name in names:
        if not NAME.fullmatch(name):
            raise ValueError(f"not a name: {name!r}")
    return ", ".join(f'"{name}"' for name in sorted(names))


def values(model: Model, *, account_id: str, gateway_arn: str) -> dict[str, str]:
    return {
        "account_id": account_id,
        "gateway_arn": gateway_arn,
        "public_metrics": cedar_set(model.metric_names("public")),
        "all_metrics": cedar_set(model.metric_names()),
        "dimensions": cedar_set(model.dimension_names()),
        "max_rows": str(model.limits.max_rows),
    }


def render(name: str, model: Model, *, account_id: str, gateway_arn: str) -> str:
    """The template with its placeholders filled. Refuses any template syntax templatefile would read
    differently: a directive (%{), an escaped interpolation ($${) or an unknown placeholder."""
    text = template(name)
    if "%{" in text or "$${" in text:
        raise ValueError(f"{name}: template directives and escapes are not allowed")
    used = set(PLACEHOLDER.findall(text))
    if not REQUIRED <= used or used - REQUIRED - OPTIONAL:
        raise ValueError(f"{name}: placeholders {sorted(used)}; required {sorted(REQUIRED)}, optional {sorted(OPTIONAL)}")
    if text.count("${gateway_arn}") != 1:
        raise ValueError(f"{name}: the gateway ARN appears {text.count('${gateway_arn}')} times, expected once")
    filled = values(model, account_id=account_id, gateway_arn=gateway_arn)
    rendered = PLACEHOLDER.sub(lambda match: filled[match.group(1)], text)
    if "${" in rendered:
        raise ValueError(f"{name}: an interpolation is left after rendering")
    return rendered


def render_for_tests(name: str, model: Model | None = None) -> str:
    return render(name, model or semantic_model.load(), account_id=TEST_ACCOUNT, gateway_arn=TEST_GATEWAY_ARN)


def golden_path(name: str) -> Path:
    return RENDERED / f"{name}.cedar"


def differences() -> list[str]:
    """Names whose golden file is missing, differs, or has no template."""
    model = semantic_model.load()
    names = policy_names()
    problems = [
        name for name in names
        if not golden_path(name).exists() or golden_path(name).read_text(encoding="utf-8").replace("\r\n", "\n") != render_for_tests(name, model)
    ]
    extra = sorted(path.stem for path in RENDERED.glob("*.cedar") if path.stem not in names)
    return problems + extra


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="exit 1 if a golden file differs")
    mode.add_argument("--write", action="store_true", help="rewrite the golden files")
    args = parser.parse_args(argv)
    if args.write:
        RENDERED.mkdir(parents=True, exist_ok=True)
        model = semantic_model.load()
        for name in policy_names():
            golden_path(name).write_text(render_for_tests(name, model), encoding="utf-8", newline="\n")
            print(f"wrote {golden_path(name).name}")
        return 0
    problems = differences()
    for name in problems:
        print(f"differs: {name}")
    print(f"{len(policy_names())} policies, {len(problems)} differences")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
