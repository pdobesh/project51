"""What must never be in the bootstrap. Reads the golden files and the templates only: no AWS, no Terraform.

`terraform test` proves that the golden files are what Terraform renders; these rules say which golden files are
acceptable. tests/test_bootstrap_rules.py runs them in CI, and the owner's apply tool runs them before a plan.
Every function returns a list of problems. An empty list is a pass.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
GOLDEN = HERE / "tests" / "golden"
REPOSITORY = HERE.parent.parent
BRIEFS = ("11", "12", "13", "14", "15")

INLINE_LIMIT, MANAGED_LIMIT, TRUST_LIMIT = 10_240, 6_144, 2_048  # characters, white space not counted

APPLY = "rl-data-ci-apply"
WITH_MANAGED_PARTS = {APPLY, "rl-data-ci-plan"}
NEVER_A_SERVICE_ROLE = re.compile(r"rl-data-(ci-.+|operator|agent|eval)")

# AWS has no resource type for these actions. Each needs the Region condition.
STAR_ACTIONS = {
    "states:ValidateStateMachineDefinition",
    "logs:DescribeLogGroups",
    "ssm:DescribeParameters",
    "bedrock-agentcore:CreateGateway",
    "bedrock-agentcore:CreatePolicyEngine",
}
CREATE_WITH_TAG = {"bedrock-agentcore:CreateGateway", "bedrock-agentcore:CreatePolicyEngine"}

# Who has lambda:AddPermission can open a function to another account. An entry is (policy, Sid): reason. The base
# of rl-data-ci-apply denies the action too, so an exception also needs a change there.
ADD_PERMISSION_REASONS: dict[tuple[str, str], str] = {}

# The names of these resources are written out: whoever may change any function rl-data-* can run code under the
# role of another brief (PLAN.md 10.6).
EXACT = re.compile(r"arn:aws:(?:lambda:[^:]*:[^:]*:(?:function|layer)|states:[^:]*:[^:]*:(?:stateMachine|execution)"
                   r"|events:[^:]*:[^:]*:rule|scheduler:[^:]*:[^:]*:schedule)[:/](.*)")
EXACT_NAME = {
    "scheduler": re.compile(r"default/rl-data-[a-z0-9-]+"),
    "states": re.compile(r"rl-data-[a-z0-9-]+(:\*)?"),  # `:*` only for executions, checked below
    "lambda": re.compile(r"rl-data-[a-z0-9-]+"),
    "events": re.compile(r"rl-data-[a-z0-9-]+"),
}

OIDC = "token.actions.githubusercontent.com:"
SUB = "repo:pdobesh@354404008/project51@1508367298:"
WORKFLOW_REF = re.compile(r"pdobesh/project51/\.github/workflows/[a-z0-9-]+\.yml@refs/heads/main")
# The one pattern in a trust policy: AgentCore adds a random suffix to the ID of a gateway.
GATEWAY_PATTERN = re.compile(r"arn:aws:bedrock-agentcore:eu-north-1:\d{12}:gateway/rl-data-tools-\*")


def load(golden: Path = GOLDEN) -> tuple[dict[str, dict], dict[str, dict]]:
    """The roles and the managed policies, by name."""
    return tuple({p.stem: json.loads(p.read_text(encoding="utf-8")) for p in sorted(folder.glob("*.json"))}
                 for folder in (golden, golden / "managed"))


def as_list(value) -> list:
    return value if isinstance(value, list) else [value]


def size(policy: dict) -> int:
    return len(re.sub(r"\s", "", json.dumps(policy)))


def policies(roles: dict, managed: dict) -> list[tuple[str, dict]]:
    """Every permission policy with its name."""
    inline = [(name, policy) for role in roles.values() for name, policy in role["inline_policies"].items()]
    return inline + [(name, document["policy"]) for name, document in managed.items()]


def sizes(roles: dict, managed: dict) -> list[tuple[int, int, str]]:
    return ([(sum(map(size, role["inline_policies"].values())), INLINE_LIMIT, f"{name} inline") for name, role in roles.items()]
            + [(size(document["policy"]), MANAGED_LIMIT, f"{name} managed") for name, document in managed.items()]
            + [(size(role["trust_policy"]), TRUST_LIMIT, f"{name} trust") for name, role in roles.items()])


def part_problems(name: str, statements: list[dict]) -> list[str]:
    """A part is what a brief adds to a role it does not own."""
    problems = []
    for s in statements:
        sid = f"{name}/{s.get('Sid')}"
        if s.get("Effect") != "Allow":
            problems.append(f"{sid}: a part holds Allow statements only")
        if any(a.lower().startswith("iam:") for a in as_list(s.get("Action", []))):
            problems.append(f"{sid}: no IAM action in a part; iam:PassRole is derived from trust.service")
    return problems


def statement_problems(name: str, s: dict) -> list[str]:
    sid = f"{name}/{s.get('Sid')}"
    if s["Effect"] == "Deny":
        # Brief 15's own function may not read the answers of the drills; a Deny in a role's own policy takes nothing
        # from another brief.
        return []
    if set(s) - {"Sid", "Effect", "Action", "Resource", "Condition"} or not {"Action", "Resource"} <= set(s):
        return [f"{sid}: an Allow has Action and Resource, never NotAction, NotResource or Principal"]
    problems, actions, equals = [], as_list(s["Action"]), s.get("Condition", {}).get("StringEquals", {})
    if any("*" in a or "?" in a for a in actions):
        problems.append(f"{sid}: wildcard in an action")
    if "lambda:AddPermission" in actions and not ADD_PERMISSION_REASONS.get((name, s.get("Sid"))):
        problems.append(f"{sid}: lambda:AddPermission without a reason in ADD_PERMISSION_REASONS")
    if any(a.startswith("iam:") for a in actions):
        if name == APPLY and actions == ["iam:PassRole"]:
            pass  # pass_role_problems looks at it
        elif not (name in WITH_MANAGED_PARTS and actions == ["iam:GetRole"]):
            problems.append(f"{sid}: only {APPLY} may pass a role, and only the plan and apply roles may read one")
    if any(a.startswith("s3:") for a in actions) and actions != ["s3:CreateBucket"] and "s3:ResourceAccount" not in equals:
        problems.append(f"{sid}: an S3 statement needs s3:ResourceAccount, a bucket ARN names no account")
    for resource in as_list(s["Resource"]):
        if resource == "*":
            if not set(actions) <= STAR_ACTIONS:
                problems.append(f'{sid}: "Resource": "*" with {sorted(set(actions) - STAR_ACTIONS)}')
            if equals.get("aws:RequestedRegion") != "eu-north-1":
                problems.append(f'{sid}: "Resource": "*" without the Region condition')
            if set(actions) & CREATE_WITH_TAG and equals.get("aws:RequestTag/Project") != "aws-reliability-lab":
                problems.append(f"{sid}: creating without the tag Project")
            continue
        parts = resource.split(":", 5)
        if len(parts) != 6 or parts[0] != "arn" or any("*" in p or "?" in p for p in parts[:5]) or parts[5].startswith("*"):
            problems.append(f"{sid}: {resource} is not an ARN with a service, a Region and an account")
            continue
        service, kind = parts[2], re.split(r"[:/]", parts[5])[0]
        if "*" in kind or "?" in kind:
            problems.append(f"{sid}: {resource} has a wildcard in the kind of resource")
        exact = EXACT.fullmatch(resource)
        if exact and (not EXACT_NAME[service].fullmatch(exact.group(1)) or (exact.group(1).endswith("*") and kind != "execution")):
            problems.append(f"{sid}: {resource} does not name one {kind}")
        elif not exact and service in ("lambda", "states", "events", "scheduler"):
            problems.append(f"{sid}: {resource} is a kind of resource the rules do not know")
    return problems


def trusted_services(role: dict) -> list[str]:
    return [s["Principal"]["Service"] for s in role["trust_policy"]["Statement"] if "Service" in s["Principal"]]


def pass_role_problems(roles: dict, managed: dict) -> list[str]:
    """iam:PassRole of the apply role is exactly what the trust policies ask for, one condition per service."""
    wanted = {(role, service) for role, document in roles.items() for service in trusted_services(document)}
    problems = [f"{role}: {service} may never assume this role" for role, service in sorted(wanted) if NEVER_A_SERVICE_ROLE.fullmatch(role)]
    found, denied = set(), None
    for s in roles[APPLY]["inline_policies"][APPLY]["Statement"]:
        if as_list(s.get("Action", [])) != ["iam:PassRole"]:
            continue
        if s["Effect"] == "Deny":
            denied = {r.rsplit("/", 1)[-1] for r in as_list(s.get("NotResource", []))}
            continue
        service = s.get("Condition", {}).get("StringEquals", {}).get("iam:PassedToService")
        names = [r.removeprefix("arn:aws:iam::111122223333:role/rl/data/") for r in as_list(s["Resource"])]
        if not isinstance(service, str) or any(name not in roles for name in names):
            problems.append(f"{s['Sid']}: iam:PassRole names exact roles and one iam:PassedToService")
            continue
        found |= {(name, service) for name in names}
        if service == "lambda.amazonaws.com":
            functions = as_list(s["Condition"].get("ArnEquals", {}).get("iam:AssociatedResourceArn", []))
            prefix = "arn:aws:lambda:eu-north-1:111122223333:function:"
            if len(names) != 1 or prefix + names[0] not in functions or any("*" in f or not f.startswith(prefix) for f in functions):
                problems.append(f"{s['Sid']}: a role goes to its own function only, by iam:AssociatedResourceArn")
    if found != wanted:
        problems.append(f"iam:PassRole and trust.service differ: {sorted(found ^ wanted)}")
    if denied != {role for role, _ in wanted}:
        problems.append("the Deny on passing any other role is missing or names other roles")
    return problems


def trust_problems(name: str, role: dict) -> list[str]:
    problems = []
    for s in role["trust_policy"]["Statement"]:
        sid, condition = f"{name} trust/{s['Sid']}", s.get("Condition", {})
        principal = s["Principal"]
        if set(s) - {"Sid", "Effect", "Principal", "Action", "Condition"} or s["Effect"] != "Allow" or not isinstance(principal, dict) or len(principal) != 1:
            problems.append(f"{sid}: one Allow for one kind of principal")
            continue
        text = json.dumps([principal, condition])
        for arn in as_list(condition.get("ArnLike", {}).get("aws:SourceArn", [])):
            if principal == {"Service": "bedrock-agentcore.amazonaws.com"} and GATEWAY_PATTERN.fullmatch(arn):
                text = text.replace(arn, "")
        if "*" in text or "?" in text:
            problems.append(f"{sid}: wildcard in a trust policy")
        if "Federated" in principal:
            claims = condition.get("StringEquals", {})
            sub, short = claims.get(OIDC + "sub"), {k.removeprefix(OIDC) for k in claims}
            if set(condition) != {"StringEquals"} or any(not isinstance(v, str) for v in claims.values()):
                problems.append(f"{sid}: StringEquals only, one value for each claim")
                continue
            if claims.get(OIDC + "aud") != "sts.amazonaws.com" or not sub or not sub.startswith(SUB):
                problems.append(f"{sid}: aud or sub is not ours")
                continue
            on = sub.removeprefix(SUB)
            if on == "pull_request":
                good = short == {"aud", "sub", "workflow"} and re.fullmatch(r"brief-\d\d-[a-z-]+", claims[OIDC + "workflow"])
            elif on == "ref:refs/heads/main" or re.fullmatch(r"environment:data(-ops)?", on):
                good = (short == {"aud", "sub", "job_workflow_ref", "ref"} and claims[OIDC + "ref"] == "refs/heads/main"
                        and WORKFLOW_REF.fullmatch(claims[OIDC + "job_workflow_ref"]))
            else:
                good = False
            if not good or s["Action"] != "sts:AssumeRoleWithWebIdentity":
                problems.append(f"{sid}: not one of the three forms of docs/lab-settings.md")
        elif s["Action"] != "sts:AssumeRole" or (condition and "aws:SourceAccount" not in condition.get("StringEquals", {})):
            problems.append(f"{sid}: sts:AssumeRole, and a source condition names this account")
        elif "Service" in principal and not condition and principal["Service"] != "lambda.amazonaws.com":
            problems.append(f"{sid}: {principal['Service']} needs a source_arn, or it can be used for another account")
    return problems


def problems(roles: dict, managed: dict) -> list[str]:
    found = []
    for name, role in roles.items():
        if (role["path"], role["max_session_duration"], role["exclusive_inline"]) != ("/rl/data/", 3600, [name]) or set(role["inline_policies"]) != {name}:
            found.append(f"{name}: path /rl/data/, sessions of 3600 s, one inline policy named like the role")
        expected = sorted(key for key, document in managed.items() if document["attached_to"] == name)
        if sorted(role["managed_policies"]) != expected or (expected and name not in WITH_MANAGED_PARTS):
            found.append(f"{name}: attached managed policies {role['managed_policies']}, expected {expected}")
        found += trust_problems(name, role)
    for name, policy in policies(roles, managed):
        sids = [s.get("Sid") for s in policy["Statement"]]
        if None in sids or len(set(sids)) != len(sids):
            found.append(f"{name}: every statement has a Sid of its own")
        for s in policy["Statement"]:
            found += statement_problems(name, s)
    for name, document in managed.items():
        found += part_problems(name, document["policy"]["Statement"])
    found += pass_role_problems(roles, managed)
    found += [f"{name}: {used} characters, the limit is {limit}" for used, limit, name in sizes(roles, managed) if used > limit]
    return found


def held_back(path: Path = HERE / "held-back.yaml") -> dict[str, str]:
    """Roles the owner has not approved yet, with the reason."""
    import yaml

    return yaml.safe_load(path.read_text(encoding="utf-8"))["held_back"] or {}


def held_back_problems(held: dict[str, str], handed_in: set[str], roles: dict, managed: dict) -> list[str]:
    found = [f"held-back.yaml: no roles.yaml has the role {name}" for name in sorted(set(held) - handed_in)]
    found += [f"held-back.yaml: {name} needs a reason" for name, reason in held.items() if not reason]
    for name in sorted(held):
        arn = re.compile(rf":role/rl/data/{re.escape(name)}(?![a-z0-9-])")
        if name in roles or any(arn.search(json.dumps(policy)) for _, policy in policies(roles, managed)):
            found.append(f"{name} is held back, but the bootstrap creates it or names it in a policy")
    return found


def template_problems(repository: Path = REPOSITORY) -> list[str]:
    """The files the briefs hand in. A part must be readable without Terraform, so nothing hides in a directive."""
    found, own, parts = [], {}, []
    for brief in BRIEFS:
        folder = repository / f"brief-{brief}" / "bootstrap" / "policies"
        roles_file = folder.parent / "roles.yaml"  # goes through templatefile() too
        for path in [*([roles_file] if roles_file.is_file() else []), *sorted(folder.glob("*.tftpl"))]:
            source = path.read_text(encoding="utf-8")
            if "%{" in source or re.search(r"(?<!\$)\$\{(?![a-z_]+\})", source):
                found.append(f"brief-{brief}/{path.name}: only ${{name}} placeholders, no directive and no function")
            if path == roles_file:
                continue
            stem, dot, rest = path.name.partition(".")
            if rest == "json.tftpl":
                own[stem] = brief
            elif rest == f"brief-{brief}.json.tftpl":
                parts.append((stem, brief))
                found += part_problems(f"brief-{brief}/{stem}", json.loads(source)["Statement"])
            else:
                found.append(f"brief-{brief}/{path.name}: a name the bootstrap does not read")
    found += [f"brief-{brief}: a part for its own role {role}" for role, brief in parts if own.get(role) == brief and role not in WITH_MANAGED_PARTS]
    return found + [f"brief-{brief}: a part for the unknown role {role}" for role, brief in parts if role not in own]
