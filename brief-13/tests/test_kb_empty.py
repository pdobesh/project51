"""The tool that empties the buckets before terraform destroy, against a fake S3 that keeps object versions."""

from __future__ import annotations

import subprocess
import sys
import types

import pytest

from kb import build_index, contract
from search import handler
from tests.fake_aws import ACCOUNT, AwsError, FakeAws
from tools import kb_empty

READS = {"get_parameter", "list_indexes", "list_vectors", "list_object_versions"}
DELETES = {"delete_index", "delete_objects"}
RUN = ["--profile", "owner", "--yes"]


class Buckets(FakeAws):
    """`history` holds (key, version ID, size) with size None for a delete marker, sorted like S3 lists it.

    `refused` maps a key to the codes that S3 gives for the next deletes of it.
    """

    VERSIONS_PAGE = 1_000

    def __init__(self) -> None:
        super().__init__()
        self.history: list[tuple[str, str, int | None]] = []
        self.refused: dict[str, list[str]] = {}
        self.parameters = {kb_empty.SWITCH: "false"}

    def store(self, key: str, *sizes: int | None) -> None:
        """Versions of one key, the newest first."""
        self.history += [(key, f"{key}#{number:04}", size) for number, size in enumerate(sizes)]
        self.history.sort(key=lambda entry: entry[:2])

    def list_object_versions(self, **request):
        self._call("list_object_versions", request)
        assert ("KeyMarker" in request) == ("VersionIdMarker" in request)
        after = (request.get("KeyMarker", ""), request.get("VersionIdMarker", ""))
        left = [entry for entry in self.history if entry[:2] > after]
        page, answer = left[: self.VERSIONS_PAGE], {"IsTruncated": len(left) > self.VERSIONS_PAGE}
        newest = {key: version for key, version, _ in reversed(self.history)}
        for key, version, size in page:
            entry = {"Key": key, "VersionId": version, "IsLatest": newest[key] == version}
            if size is None:
                answer.setdefault("DeleteMarkers", []).append(entry)
            else:
                answer.setdefault("Versions", []).append({**entry, "Size": size})
        if answer["IsTruncated"]:
            answer.update(NextKeyMarker=page[-1][0], NextVersionIdMarker=page[-1][1])
        return answer

    def delete_objects(self, **request):
        self._call("delete_objects", request)
        objects = request["Delete"]["Objects"]
        assert 1 <= len(objects) <= 1_000
        errors, gone = [], set()
        for entry in objects:
            key, version = entry["Key"], entry["VersionId"]  # without a version S3 only adds a delete marker
            if codes := self.refused.get(key):
                errors.append({"Key": key, "VersionId": version, "Code": codes.pop(0), "Message": f"arn {ACCOUNT}"})
            else:
                gone.add((key, version))
        self.history = [entry for entry in self.history if entry[:2] not in gone]
        assert request["Delete"]["Quiet"] is True
        return {"Errors": errors} if errors else {}

    def get_parameter(self, **request):
        self._call("get_parameter", request)
        if request["Name"] not in self.parameters:
            raise AwsError("ParameterNotFound")
        return {"Parameter": {"Value": self.parameters[request["Name"]]}}

    def names(self) -> set[str]:
        return {name for name, _ in self.calls}

    def is_empty(self) -> bool:
        return not self.indexes and not self.history


@pytest.fixture
def buckets() -> Buckets:
    fake = Buckets()
    for number, size in enumerate((2, 3, 0, 1), 1):  # more indexes than one page of the fake shows
        fake.indexes[f"rl-kb-v{number}"] = {f"c{vector}": {} for vector in range(size)}
    fake.store("cache/one.json", 100)
    fake.store("docs/v1/a.md", 20, 10)
    fake.store("docs/v1/gone.md", None, 5)
    fake.store("kb/manifests/v1.ndjson", 1_000)
    return fake


# --- the rules of a tool that only the owner runs -------------------------------------------------


def test_without_yes_nothing_is_deleted_and_the_counts_are_shown(buckets, capsys):
    before = (dict(buckets.indexes), list(buckets.history))
    assert kb_empty.main(["--profile", "owner"], buckets.aws()) == 0
    out = capsys.readouterr().out
    assert "4 indexes" in out and "rl-kb-v2: 3 vectors" in out and "rl-kb-v3: 0 vectors" in out
    assert "3 objects, 5 versions, 1 delete markers, 1,135 bytes" in out
    assert "cannot be undone" in out and "release records" in out and "not committed" in out
    assert "Nothing was changed" in out and "switched off" in out
    assert (buckets.indexes, buckets.history) == before and buckets.names() <= READS


@pytest.mark.parametrize(
    "argv",
    [
        ["--yes"],  # no profile
        ["--profile", "owner", "--ye"],
        ["--profile", "owner", "--y"],
        ["--prof", "owner", "--yes"],
        [*RUN, "--bucket", "another-bucket"],
        [*RUN, "another-bucket"],
    ],
)
def test_a_wrong_command_line_reaches_nothing(buckets, argv):
    with pytest.raises(SystemExit) as stopped:
        kb_empty.main(argv, buckets.aws())
    assert stopped.value.code == 2 and buckets.calls == []


def test_the_named_profile_is_used(monkeypatch):
    seen = []
    monkeypatch.setitem(
        sys.modules, "boto3", types.SimpleNamespace(setup_default_session=lambda **session: seen.append(session))
    )
    monkeypatch.setattr(build_index, "connect", lambda: seen.append("connect") or "clients")
    assert kb_empty.connect("owner") == "clients"
    assert seen == [{"profile_name": "owner"}, "connect"], "the profile is set before the first client"


def test_it_runs_as_a_script_from_any_folder(tmp_path):
    script = contract.ROOT / "tools" / "kb_empty.py"
    done = subprocess.run([sys.executable, str(script), "--help"], cwd=tmp_path, capture_output=True, text=True)
    assert done.returncode == 0 and "--profile" in done.stdout, done.stderr


# --- a live search is never emptied ---------------------------------------------------------------


def test_a_search_that_is_on_stops_it_and_the_way_out_is_said(buckets, capsys):
    buckets.parameters[kb_empty.SWITCH] = "true"
    assert kb_empty.main(RUN, buckets.aws()) == 2
    err = capsys.readouterr().err
    assert "switched on" in err and "--name /rl/data/kb/enabled --value false" in err
    assert buckets.names() <= READS


def test_a_switch_that_cannot_be_read_stops_it(buckets, capsys):
    buckets.fail["get_parameter"] = [AwsError("AccessDeniedException")]
    assert kb_empty.main(RUN, buckets.aws()) == 1
    shown = capsys.readouterr()
    assert "AccessDeniedException" in shown.err
    assert "arn:" not in shown.out + shown.err and ACCOUNT not in shown.out + shown.err
    assert buckets.names() <= READS


@pytest.mark.parametrize("value", ["true", "false", "True", " true", "", None])
def test_on_means_what_the_search_function_means(buckets, monkeypatch, value):
    pointer = "/rl/data/kb/index_live"
    values = {pointer: "3"} | ({} if value is None else {kb_empty.SWITCH: value})
    reader = types.SimpleNamespace(
        get_parameters=lambda Names: {"Parameters": [{"Name": n, "Value": values[n]} for n in Names if n in values]}
    )
    monkeypatch.setattr(handler, "client", lambda service: reader)
    monkeypatch.setenv("ENABLED_PARAMETER", kb_empty.SWITCH)
    monkeypatch.setenv("INDEX_LIVE_PARAMETER", pointer)
    try:
        answers = bool(handler.live_version())
    except handler.Disabled:
        answers = False
    buckets.parameters = values
    assert kb_empty.switched_on(buckets.aws()) is answers


# --- deleting -------------------------------------------------------------------------------------


def test_everything_goes_and_nothing_else_is_called(buckets, capsys):
    assert kb_empty.main(RUN, buckets.aws()) == 0
    assert buckets.is_empty()
    assert buckets.names() - READS == DELETES
    out = capsys.readouterr().out
    assert "Both buckets are empty" in out
    assert "docs-bucket" not in out and "vector-bucket" not in out, "a bucket name holds the account ID"


def test_empty_buckets_need_no_delete(capsys):
    fake = Buckets()
    assert kb_empty.main(RUN, fake.aws()) == 0
    assert fake.names() <= READS and "Both buckets are empty" in capsys.readouterr().out


@pytest.mark.parametrize("page", [1_000, 700])
def test_more_versions_than_one_call_takes(page, capsys):
    fake = Buckets()
    fake.VERSIONS_PAGE = page
    for number in range(850):
        fake.store(f"cache/{number:04}.json", *((None, 7, 7) if number % 2 else (7, 7)))
    assert kb_empty.main(RUN, fake.aws()) == 0
    assert fake.is_empty()
    sizes = [len(request["Delete"]["Objects"]) for name, request in fake.calls if name == "delete_objects"]
    assert sizes == [1_000, 1_000, 125]
    assert "425 objects, 1,700 versions, 425 delete markers, 11,900 bytes" in capsys.readouterr().out


def test_a_key_refused_once_is_deleted_by_the_next_try(buckets, capsys):
    buckets.refused = {"docs/v1/a.md": ["InternalError", "InternalError", "SlowDown"]}
    assert kb_empty.main(RUN, buckets.aws()) == 0
    assert buckets.is_empty() and buckets.count("delete_objects") == 3 and buckets.waits == [2.0, 4.0]


def test_a_key_refused_for_ever_is_no_success(buckets, capsys):
    buckets.refused = {"docs/v1/a.md": ["AccessDenied"] * 100}
    assert kb_empty.main(RUN, buckets.aws()) == 2
    shown = capsys.readouterr()
    assert "2 object versions and delete markers are still there" in shown.err
    assert "AccessDenied 2 times" in shown.err
    assert "Both buckets are empty" not in shown.out and ACCOUNT not in shown.out + shown.err
    assert {key for key, _, _ in buckets.history} == {"docs/v1/a.md"}


def test_a_busy_service_is_asked_again(buckets):
    buckets.fail["delete_index"] = [AwsError("TooManyRequestsException")]
    buckets.fail["delete_objects"] = [AwsError("SlowDown")]
    assert kb_empty.main(RUN, buckets.aws()) == 0
    assert buckets.is_empty()


@pytest.mark.parametrize("operation", ["delete_index", "delete_objects", "list_object_versions"])
def test_a_run_that_stopped_anywhere_can_be_repeated(buckets, operation, capsys, monkeypatch):
    monkeypatch.setattr(kb_empty, "BATCH", 2)
    buckets.fail[operation] = [None, AwsError("AccessDeniedException")]
    assert kb_empty.main(RUN, buckets.aws()) == 1
    shown = capsys.readouterr()
    assert "AccessDeniedException" in shown.err and "Both buckets are empty" not in shown.out
    assert "arn:" not in shown.out + shown.err and ACCOUNT not in shown.out + shown.err
    assert not buckets.is_empty()
    assert kb_empty.main(RUN, buckets.aws()) == 0
    assert buckets.is_empty()


def test_the_documents_stay_until_every_index_is_gone(buckets):
    buckets.fail["delete_index"] = [None, AwsError("AccessDeniedException")]
    assert kb_empty.main(RUN, buckets.aws()) == 1
    assert len(buckets.history) == 6 and buckets.count("delete_objects") == 0


def test_an_index_that_is_gone_already_is_fine(buckets):
    delete = buckets.delete_index

    def delete_index(**request):
        delete(**request)
        raise AwsError("NotFoundException")  # the retry of a call whose first answer was lost

    buckets.delete_index = delete_index
    assert kb_empty.main(RUN, buckets.aws()) == 0
    assert buckets.is_empty()


def test_what_was_written_meanwhile_is_seen(buckets, capsys):
    delete = buckets.delete_objects

    def delete_objects(**request):
        buckets.indexes["rl-kb-v5"] = {}
        return delete(**request)

    buckets.delete_objects = delete_objects
    assert kb_empty.main(RUN, buckets.aws()) == 2
    shown = capsys.readouterr()
    assert "something was written while this ran" in shown.err and "Both buckets are empty" not in shown.out
