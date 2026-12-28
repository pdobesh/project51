"""docs/runbook-owner.md against the code: does every tool, option, file and name in a command exist?

The runbook and the tools are read as text (ast). No tool is imported and no command is run. Options of aws, gh, git and
terraform are not checked; nothing here proves that a command works on AWS.
"""

from __future__ import annotations

import ast
import json
import re
import shlex
from datetime import date, timedelta
from pathlib import Path

import pytest
import yaml

from tests.root_files import BRIEF, ROOT, root_file

TEXT = (BRIEF / "docs" / "runbook-owner.md").read_text(encoding="utf-8")
BLOCKS = [block.strip("\n") for block in re.findall(r"^```bash\n(.*?)^```$", TEXT, re.M | re.S)]
FIELDS = ("Why", "Before", "Do", "Good result", "If it fails", "Cost", "Undo")
OUR_PACKAGES = ("tools", "collectors", "gateway")


# --- argparse, read from the source ---------------------------------------------------------------------------------


def literal(node, constants):
    """The value of a node, None when only a run would tell."""
    if isinstance(node, ast.Name):
        return constants.get(node.id)
    if isinstance(node, ast.Call) and getattr(node.func, "id", "") in ("sorted", "list", "tuple") and node.args:
        value = literal(node.args[0], constants)
        return None if value is None else list(value)
    if isinstance(node, ast.Dict):  # only the keys matter for `choices`
        keys = [literal(key, constants) for key in node.keys]
        return None if None in keys else dict.fromkeys(keys)
    try:
        return ast.literal_eval(node)
    except ValueError:
        return None


def method(node) -> str:
    return node.func.attr if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) else ""


class Parser:
    """The arguments of one argparse program, per subcommand. The key "" stands for the program itself."""

    def __init__(self, source: str):
        tree = ast.parse(source)
        constants, variables, self.commands = {}, {}, set()
        for node in tree.body:
            if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
                constants[node.targets[0].id] = literal(node.value, constants)
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and method(node.value) == "add_parser":
                name = ast.literal_eval(node.value.args[0])
                variables[node.targets[0].id] = [name]
                self.commands.add(name)
        for node in ast.walk(tree):  # for command in (mart, build, limit): command.add_argument(...)
            if isinstance(node, ast.For) and isinstance(node.iter, ast.Tuple) and isinstance(node.target, ast.Name):
                names = [name for item in node.iter.elts for name in variables.get(getattr(item, "id", ""), [])]
                if names:
                    variables[node.target.id] = names
        self.options, self.positionals = {}, {}
        for node in ast.walk(tree):
            if method(node) != "add_argument":
                continue
            keywords = {item.arg: literal(item.value, constants) for item in node.keywords}
            found = {"flag": str(keywords.get("action")).startswith("store_"), "choices": keywords.get("choices"),
                     "required": keywords.get("required") is True}
            for command in variables.get(getattr(node.func.value, "id", ""), [""]):
                for name in (ast.literal_eval(argument) for argument in node.args):
                    (self.options if name.startswith("-") else self.positionals).setdefault(command, {})[name] = found

    def problems(self, arguments: list[str]) -> list[str]:
        found, command, rest, given = [], "", list(arguments), set()
        if self.commands:
            command = rest.pop(0) if rest else ""
            if command not in self.commands:
                return [f"no subcommand {command!r}"]
        options = self.options.get("", {}) | self.options.get(command, {})
        positionals = list(self.positionals.get(command, {}).values())
        while rest:
            word = rest.pop(0)
            if word.startswith("-"):
                given.add(word)
                if word not in options:
                    found.append(f"no option {word}")
                    continue
                if options[word]["flag"]:
                    continue
                if not rest or rest[0].startswith("--"):
                    found.append(f"{word} has no value")
                    continue
                value, choices = rest.pop(0), options[word]["choices"]
            elif positionals:
                value, choices = word, positionals[0]["choices"]
            else:
                found.append(f"no positional argument for {word!r}")
                continue
            if choices is not None and value not in [str(choice) for choice in choices]:
                found.append(f"{value!r} is not one of the choices")
        return found + [f"{name} is missing" for name, option in options.items() if option["required"] and name not in given]


SAMPLE = """
KINDS = {"a": 1, "b": 2}
parser = argparse.ArgumentParser()
commands = parser.add_subparsers()
one = commands.add_parser("one")
one.add_argument("--kind", required=True, choices=sorted(KINDS))
two = commands.add_parser("two")
for command in (one, two):
    command.add_argument("--profile", required=True)
two.add_argument("--dry", action="store_true")
"""


@pytest.mark.parametrize("arguments, problem", [
    ("one --kind a --profile p", None),
    ("two --profile p --dry", None),
    ("three", "no subcommand"),
    ("one --kind c --profile p", "choices"),
    ("one --kind a", "--profile is missing"),
    ("two --kind a --profile p", "no option --kind"),
    ("two --profile --dry", "no value"),
    ("two --profile p more", "no positional"),
])
def test_the_check_itself_finds_mistakes(arguments, problem):
    found = " ".join(Parser(SAMPLE).problems(arguments.split()))
    assert problem in found if problem else not found


# --- the commands of the runbook ------------------------------------------------------------------------------------


def simple_commands(block: str) -> list[tuple[Path, list[str]]]:
    """(folder, words) of the commands in a block, also in ( ) and loops. The text inside "$( )" stays one word."""
    lexer = shlex.shlex(block, posix=True, punctuation_chars="();<>|&")
    lexer.commenters, lexer.whitespace_split = "", True
    found, words, folder = [], [], BRIEF
    for word in [*lexer, ";"]:
        if not word or not set(word) <= set("();|&"):
            words.append(word)
            continue
        while words and (words[0] == "do" or re.match(r"[A-Z_]+=", words[0])):
            words.pop(0)
        if words[:1] == ["cd"] and not words[1].startswith("/"):
            folder = (folder / words[1]).resolve()
        elif words and words[0] != "for":  # the names of a loop are checked by their own tests
            found.append((folder, words))
        words = []
        if word.startswith(")"):
            folder = BRIEF
    return found


COMMANDS = [found for block in BLOCKS for found in simple_commands(block)]


def python_calls():
    """(source file, arguments) of every call of one of our Python programs."""
    for folder, words in COMMANDS:
        if not re.search(r"^\$PY$|(^|/)python(3\.12)?(\.exe)?$|^py\.exe$", words[0]):
            continue
        rest = [word for word in words[1:] if word != "-3.12"]
        if rest[0] == "-m" and rest[1].split(".")[0] in OUR_PACKAGES:
            yield folder / (rest[1].replace(".", "/") + ".py"), rest[2:]
        elif rest[0].endswith(".py"):
            yield folder / rest[0], rest[1:]
        else:
            assert rest[0] == "-c" or rest[:2] == ["-m", "venv"], words


CALLS = list(python_calls())


def test_no_tool_call_is_missed():
    called = [name for block in BLOCKS for name in re.findall(r"(?:-m (?:tools|collectors|gateway)\.|tools/)(\w+)", block)]
    assert sorted(path.stem for path, _ in CALLS) == sorted(called)
    assert set(called) >= {"probe_data", "apply", "load_raw", "empty_buckets", "teardown", "measure", "scoreboard", "parity",
                           "make_volume", "collect"}


@pytest.mark.parametrize("path, arguments", CALLS, ids=[f"{path.stem} {' '.join(arguments)}" for path, arguments in CALLS])
def test_a_tool_has_the_options(path, arguments):
    assert path.is_file(), f"{path.relative_to(ROOT)} does not exist"
    problems = Parser(path.read_text(encoding="utf-8")).problems(arguments)
    assert not problems, "; ".join(problems)


def test_one_command_per_block_and_no_placeholder():
    assert len(BLOCKS) > 50
    for block in BLOCKS:
        assert "\n" not in block and not block.endswith("\\"), block
        if not re.search(r"\bsed ", block):  # sed replaces the placeholder of an example file
            assert not re.search(r"<[A-Za-z][^>]*>", block), block


def test_windows_programs_and_profiles():
    for block in BLOCKS:
        assert not re.search(r"(^|[ (])(aws|gh|git|terraform|python|python3|pip)(?= )", block), block
        assert not re.search(r"\bexport\b.*(AWS_|PROFILE=\")", block), block
        assert not re.search(r"--profile (?!\"\$PROFILE\"|default\b)", block), block
        if "terraform.exe" in block:
            assert block.startswith('WSLENV=AWS_PROFILE AWS_PROFILE="$PROFILE" terraform.exe '), block


def test_files_of_the_commands_exist():
    checked = set()
    for folder, words in COMMANDS:
        if re.search(r"\.exe$", words[0]) and words[0] not in ("py.exe", "terraform.exe"):
            continue  # bucket prefixes and repository names, not files
        for word in words[1:]:
            word = word.removeprefix("-chdir=")
            if not re.fullmatch(r"(\.\./)*[\w.-]+(/[\w.-]+)+", word):
                continue
            # Made by a step before, or in another repository that has no result yet.
            if re.match(r"(build|results)/|\.\./\.\./project50/", word) or word.endswith(("/backend.hcl", "/terraform.tfvars")):
                continue
            assert (folder / word).exists(), word
            checked.add(word)
    assert {"ci/install_dbt.sh", "bootstrap/backend.hcl.example", "bootstrap/terraform.tfvars.example", "infra/11-lake/backend.hcl.example",
            "infra/11-lake/terraform.tfvars.example", "fixtures/raw", "infra/11-lake"} <= checked
    stacks = re.search(r"for STACK in ([^;]+);", TEXT)[1].split()
    assert len(stacks) == 5
    for stack in stacks:
        assert (ROOT / stack / "backend.hcl.example").is_file(), stack
        assert f"| `../{stack}` |" in TEXT
    assert re.findall(r"^STACK=(\S+)$", TEXT, re.M) == [f"../{stacks[0]}"]


def test_the_sed_commands_find_what_they_replace():
    """A changed example file would leave a placeholder, or the schedule off, without an error."""
    backends = [BRIEF / "bootstrap", BRIEF / "infra" / "11-lake", *(ROOT / s for s in re.search(r"for STACK in ([^;]+);", TEXT)[1].split())]
    for folder in backends:
        lines = [line for line in (folder / "backend.hcl.example").read_text(encoding="utf-8").splitlines() if not line.startswith("#")]
        assert re.findall(r"<[^>]+>", "\n".join(lines)) == ["<ACCOUNT_ID>"], folder
    values = (BRIEF / "bootstrap" / "terraform.tfvars.example").read_text(encoding="utf-8")
    for user in ("read-only-user", "owner-user"):
        old = f"arn:aws:iam::<ACCOUNT_ID>:user/<{user}>"
        assert values.count(old) == 1 and f"s|{old}|" in TEXT
    care = (BRIEF / "infra" / "11-lake" / "terraform.tfvars.example").read_text(encoding="utf-8")
    assert re.search(r"^care_schedule_enabled = false", care, re.M)


def test_files_and_workflows_in_the_text_exist():
    for name in set(re.findall(r"`((?:\.\./)*(?:docs|tools|ci|infra|dbt|collectors|fixtures|\.github|brief-1[2-5])/[\w./-]+\.\w+)`", TEXT)):
        if name.endswith("/terraform.tfvars"):
            continue
        assert any(path.is_file() for path in (BRIEF / name, BRIEF / "docs" / name, root_file(name))), name
    files = {"brief-11-ci": "ci.yml", "brief-11-terraform": "terraform.yml", "brief-11-dbt-deploy": "dbt-deploy.yml",
             "brief-11-dbt-pr": "dbt-pr.yml"}
    for name, file in files.items():
        assert f"`{name}`" in TEXT
        assert yaml.safe_load(root_file(f".github/workflows/{file}").read_text(encoding="utf-8"))["name"] == name


# --- names and numbers ----------------------------------------------------------------------------------------------


def models(folder: str) -> set[str]:
    return {path.stem for path in (BRIEF / "dbt" / "models" / folder).glob("*.sql")}


def volume() -> dict:
    return json.loads((BRIEF / "tools" / "make_volume.json").read_text(encoding="ascii"))


def dbt_builds() -> list[list[str]]:
    return [words for _, words in COMMANDS if words[0].endswith("/dbt")]


def test_dbt_commands_name_what_the_project_has():
    project = yaml.safe_load((BRIEF / "dbt" / "dbt_project.yml").read_text(encoding="utf-8"))
    every = {path.stem for path in (BRIEF / "dbt" / "models").rglob("*.sql")}
    assert len(dbt_builds()) == 3
    for words in dbt_builds():
        assert words[1:4] == ["build", "--target", "athena"]
        assert {word for word in words if word.startswith("--")} <= {
            "--target", "--select", "--exclude", "--exclude-resource-type", "--vars", "--full-refresh"}
        if "--select" in words:
            assert words[words.index("--select") + 1].strip("+") in every
        if "--exclude" in words:
            assert "tag:release" in words and "path:models/serve" in words and "source:rl_ops+" in words
    assert {"raw_dt_from", "raw_dt_to"} <= set(project["vars"])
    assert (BRIEF / "dbt" / "models" / "serve").is_dir()


def test_with_the_volume_loaded_every_build_has_a_window():
    """Without one a build reads all raw files, close to the limit of 1 GB. Only the rebuild after the removal has none."""
    for words in dbt_builds():
        assert ("--full-refresh" in words) != ("raw_dt_from" in " ".join(words) and "raw_dt_to" in " ".join(words))
    body = TEXT[TEXT.index("\n## Step 17:"):TEXT.index("\n## Step 18:")]
    assert body.index("-m tools.empty_buckets") < body.index("--full-refresh")


def test_the_windows_cover_every_generated_day_once():
    record, days = volume(), []
    for pair in re.findall(r"\b(\d{4}-\d\d-\d\d):(\d{4}-\d\d-\d\d)\b", TEXT):
        first, last = map(date.fromisoformat, pair)
        assert (last - first).days < 100  # partitions in one write
        days += [first + timedelta(days=n) for n in range((last - first).days + 1)]
    start = date.fromisoformat(record["start"])
    assert days == [start + timedelta(days=n) for n in range(record["days"])]
    assert f"{record['events']:,}" in TEXT and f"{record['objects']} files" in TEXT


def test_the_window_of_the_measured_build_holds_the_real_days_only():
    first, last = re.search(r"raw_dt_from: '(\d{4}-\d\d-\d\d)', raw_dt_to: '(\d{4}-\d\d-\d\d)'", TEXT).groups()
    days = {path.name.removeprefix("dt=") for path in (BRIEF / "fixtures" / "raw").glob("source=*/dt=*")}
    assert days and first <= min(days) and max(days) <= last
    record = volume()
    assert date.fromisoformat(first) >= date.fromisoformat(record["start"]) + timedelta(days=record["days"])


def test_the_event_counts_are_those_of_the_fixtures():
    lines = {}
    for path in (BRIEF / "fixtures" / "raw").rglob("events.ndjson"):
        source = path.relative_to(BRIEF / "fixtures" / "raw").parts[0].removeprefix("source=")
        lines[source] = lines.get(source, 0) + len(path.read_bytes().splitlines())
    text = " ".join(TEXT.split())
    for source, count in lines.items():
        assert f"{count} `{source}`" in text, source
    total = sum(lines.values())
    assert f"lists {total} events" in text and str(total + volume()["events"]) in text


def dropped(kind: str) -> list[str]:
    return sorted(name for names in re.findall(rf"for {kind} in ([^;]+);", TEXT) for name in names.split())


def test_the_clean_up_drops_every_table_and_view_once():
    migrations = "".join(path.read_text(encoding="utf-8") for brief in ("brief-12", "brief-15")
                         for path in sorted((ROOT / brief / "ops" / "migrations").glob("*.sql")))
    seeds = {path.stem for path in (BRIEF / "dbt" / "seeds").glob("*.csv")}
    staging = BRIEF / "dbt" / "models" / "staging"
    typed = {name for name in models("staging") if "xdb_typed_view()" in (staging / f"{name}.sql").read_text(encoding="utf-8")}
    tables = {f"rl_stg.{name}" for name in typed | {"stg_events"}} | {f"rl_core.{name}" for name in models("core") | seeds}
    tables |= {f"rl_mart.{name}" for name in models("marts")} | {f"rl_ops.{name}" for name in models("ops")}
    tables |= {f"rl_serve.{name}" for name in models("serve")}
    tables |= set(re.findall(r"^CREATE TABLE IF NOT EXISTS (\S+)", migrations, re.M))
    views = {f"rl_stg.{name}" for name in models("staging") - typed - {"stg_events"}}
    views |= set(re.findall(r"^CREATE OR REPLACE VIEW (\S+)", migrations, re.M))
    assert dropped("TABLE") == sorted(tables)
    assert dropped("VIEW") == sorted(views)


def test_pins_are_those_of_the_sources():
    sources = yaml.safe_load((BRIEF / "collectors" / "sources.yaml").read_text(encoding="utf-8"))["sources"]
    pins = {f"{source['clone']}:{source['commit']}" for source in sources.values() if source.get("clone")}
    assert set(re.findall(r"\bproject\d+:[0-9a-f]{40}\b", TEXT)) == pins


STEPS = re.findall(r"^## Step (\d+): (.+?)$(.*?)(?=^## |\Z)", TEXT, re.M | re.S)


def test_every_step_is_complete_and_in_the_table():
    assert [int(number) for number, _, _ in STEPS] == list(range(25))
    rows = re.findall(r"^\| (\d+) \| (.+?) \|", TEXT.split("\n## ")[0], re.M)
    assert rows == [(number, title) for number, title, _ in STEPS]
    for number, _, body in STEPS:
        for field in FIELDS:
            assert re.search(rf"^- \*\*{field}[:,]", body, re.M), f"step {number}: {field}"


def test_a_deletion_is_marked():
    marked = set()
    for number, _, body in STEPS:
        blocks = "\n".join(re.findall(r"^```bash\n(.*?)^```$", body, re.M | re.S))
        if re.search(r"tools\.empty_buckets|DROP TABLE|terraform\.exe .*destroy", blocks):
            assert re.search(r"^Marks: \*\*deletes", body, re.M), f"step {number}"
            marked.add(int(number))
    assert marked == {17, 20, 21, 22, 23}
