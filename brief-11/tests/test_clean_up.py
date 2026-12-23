"""tools/empty_buckets.py and tools/teardown.py. Fakes only: no AWS, no network."""

from __future__ import annotations

import pytest

from tests.fake_lake import ACCOUNT, FakeLake, assert_calls_exist, bucket_name
from tools import empty_buckets, teardown

RAW = bucket_name("raw")


# --- emptying a bucket ---

def run_empty(fake, answer="empty rl-data-raw", bucket="rl-data-raw", more=()):
    said, asked = [], []

    def ask(question):
        asked.append(question)
        return answer

    code = empty_buckets.main(["--profile", "owner", "--bucket", bucket, *more], client_for=fake.client_for, ask=ask,
                              say=said.append)
    return code, "\n".join(said), asked


def filled() -> FakeLake:
    fake = FakeLake()
    fake.page = 2
    for number in range(3):
        fake.add_version(RAW, "incoming/a", b"x", version=f"v{number}")
    fake.add_version(RAW, "incoming/a", b"", version="v3", marker=True)
    fake.add_version(RAW, "incoming/b", b"x", version="v1")
    fake.buckets[RAW]["uploads"]["upload-1"] = "incoming/c"
    fake.add_version(bucket_name("lake"), "tables/x", b"x")
    return fake


def test_deletes_versions_markers_and_uploads_of_one_bucket():
    fake = filled()
    code, said, _ = run_empty(fake)
    assert code == 0
    assert "5 object versions and delete markers" in said and "Deleted 5" in said
    assert fake.buckets[RAW]["versions"] == [] and fake.buckets[RAW]["uploads"] == {}
    assert fake.keys("lake") == ["tables/x"]
    assert ACCOUNT not in said
    assert all(call[2]["ExpectedBucketOwner"] == ACCOUNT for call in fake.calls if call[0] == "s3")
    assert_calls_exist(fake.calls)


@pytest.mark.parametrize("answer", ["", "yes", "empty rl-data-lake", "empty rl-data-ra"])
def test_only_the_exact_sentence_deletes(answer):
    fake = filled()
    code, _, asked = run_empty(fake, answer)
    assert code == 1 and len(asked) == 1
    assert len(fake.keys("raw")) == 5


def test_an_empty_bucket_needs_no_question():
    code, said, asked = run_empty(FakeLake())
    assert code == 0 and not asked and "is empty" in said


def test_a_bucket_with_tables_is_refused_but_not_for_the_external_tables():
    fake = filled()
    lake = f"s3://{bucket_name('lake')}/tables/rl_core/dim_task/uuid"
    fake.add_database("rl_core")
    fake.databases["rl_core"]["tables"]["dim_task"] = {"location": lake, "properties": {}}
    code, said, asked = run_empty(fake, "empty rl-data-lake", "rl-data-lake")
    assert code == 1 and not asked and "rl_core.dim_task" in said
    assert fake.keys("lake") == ["tables/x"]
    assert run_empty(fake)[0] == 0  # rl_raw.events points into the raw bucket


def serving() -> FakeLake:
    """A lake with files below serve/, beside it and below tables/."""
    fake, lake = FakeLake(), bucket_name("lake")
    for key in ("serve/a", "serve/b/c", "server/a", "tables/rl_core/dim_task/uuid/a"):
        fake.add_version(lake, key, b"x")
    fake.buckets[lake]["uploads"] |= {"upload-1": "serve/d", "upload-2": "tables/d"}
    fake.add_database("rl_core")
    fake.databases["rl_core"]["tables"]["dim_task"] = {
        "location": f"s3://{lake}/tables/rl_core/dim_task/uuid", "properties": {}}
    return fake


def test_a_prefix_empties_one_folder_while_other_tables_exist():
    fake = serving()
    code, said, _ = run_empty(fake, "empty rl-data-lake serve/", "rl-data-lake", ("--prefix", "serve/"))
    assert code == 0 and "Deleted 2" in said
    assert fake.keys("lake") == ["server/a", "tables/rl_core/dim_task/uuid/a"]
    assert fake.buckets[bucket_name("lake")]["uploads"] == {"upload-2": "tables/d"}
    assert_calls_exist(fake.calls)


def test_the_sentence_names_the_prefix():
    fake = serving()
    assert run_empty(fake, "empty rl-data-lake", "rl-data-lake", ("--prefix", "serve/"))[0] == 1
    assert len(fake.keys("lake")) == 4


@pytest.mark.parametrize("prefix", ["tables/", "tables/rl_core/dim_task/uuid/", "tables/rl_core/dim_task/uuid/data/"])
def test_a_prefix_with_a_table_is_refused(prefix):
    code, said, asked = run_empty(serving(), f"empty rl-data-lake {prefix}", "rl-data-lake", ("--prefix", prefix))
    assert code == 1 and not asked and "rl_core.dim_task" in said


@pytest.mark.parametrize("prefix", ["", "/", "serve", "/serve/", "serve//", "serve/*/", "../"])
def test_a_prefix_is_whole_folder_names(prefix):
    with pytest.raises(SystemExit):
        run_empty(serving(), bucket="rl-data-lake", more=("--prefix", prefix))


@pytest.mark.parametrize("tags", [{"Repo": "project51", "ManagedBy": "other"}, {"ManagedBy": "11-lake"}, {}])
def test_a_bucket_without_our_tags_is_refused(tags):
    fake = filled()
    fake.buckets[RAW]["tags"] = tags
    code, _, asked = run_empty(fake)
    assert code == 1 and not asked and len(fake.keys("raw")) == 5


def test_a_bucket_of_another_account_is_refused():
    fake = filled()
    fake.buckets[RAW]["owner"] = "444455556666"
    assert run_empty(fake)[0] == 1
    assert "DeleteObjects" not in fake.operations()


def test_an_object_that_cannot_be_deleted_ends_the_run():
    fake = filled()
    fake.locked_keys.add("incoming/b")
    code, said, _ = run_empty(fake)
    assert code == 1
    assert "stopped after 4 deletions: 1 objects were not deleted (AccessDenied)" in said


def test_the_read_only_identity_cannot_empty():
    fake = filled()
    fake.arn = f"arn:aws:iam::{ACCOUNT}:user/claude-ro"
    assert run_empty(fake)[0] == 1
    assert fake.operations() == ["GetCallerIdentity"]


@pytest.mark.parametrize("arguments", [
    ["--bucket", "rl-data-raw"],
    ["--profile", "owner"],
    ["--profile", "owner", "--bucket", "rl-data-*"],
    ["--profile", "owner", "--bucket", RAW],
    ["--prof", "owner", "--bucket", "rl-data-raw"],
])
def test_profile_and_exact_name_are_required(arguments):
    with pytest.raises(SystemExit):
        empty_buckets.main(arguments)


# --- the read-only list ---

class FakeAccount:
    """Answers the lookups from {(service, method): [page, page]}. An exception is raised instead."""

    def __init__(self, answers=None):
        self.answers, self.calls = answers or {}, []

    def client_for(self, service, region):
        assert region == "eu-north-1"
        account = self

        class Client:
            def __getattr__(self, method):
                def call(**parameters):
                    account.calls.append((service, method, dict(parameters)))
                    if method == "get_caller_identity":
                        return {"Account": ACCOUNT}
                    pages = account.answers.get((service, method), [{}])
                    if isinstance(pages, Exception):
                        raise pages
                    seen = sum(1 for call in account.calls if call[:2] == (service, method))
                    return pages[min(seen, len(pages)) - 1]
                return call
        return Client()


def run_check(answers=None):
    account, said = FakeAccount(answers), []
    code = teardown.main(["--check", "--profile", "reader"], client_for=account.client_for, say=said.append)
    return code, "\n".join(said), account


def test_nothing_left():
    code, said, account = run_check()
    assert code == 0 and "0 things are left, 0 lookups failed" in said
    assert {method for _, method, _ in account.calls} == {
        "get_caller_identity", *(lookup.operation for lookup in teardown.LOOKUPS)}


def test_lists_ours_on_every_page_and_masks_the_account():
    code, said, account = run_check({
        ("s3", "list_buckets"): [{"Buckets": [{"Name": f"tfstate-{ACCOUNT}-eu-north-1"}], "ContinuationToken": "t"},
                                 {"Buckets": [{"Name": RAW}]}],
        ("glue", "get_databases"): [{"DatabaseList": [{"Name": "rl_pr_7"}, {"Name": "default"}]}],
        ("glue", "get_tables"): [{"TableList": [{"Name": "stg_events"}]}],
        ("dynamodb", "list_tables"): [{"TableNames": ["rl-data-locks", "other"]}],
    })
    assert code == 1
    assert said.splitlines()[:-1] == [
        "left: bucket rl-data-raw-<account>-eu-north-1", "left: database rl_pr_7", "left: table rl_pr_7.stg_events",
        "left: DynamoDB table rl-data-locks"]
    assert ("s3", "list_buckets", {"MaxBuckets": 1000, "ContinuationToken": "t"}) in account.calls


def test_a_failed_lookup_is_never_nothing_left():
    code, said, _ = run_check({("iam", "list_roles"): RuntimeError(f"no access for {ACCOUNT}")})
    assert code == 2 and "NOT CHECKED: role" in said and ACCOUNT not in said


def test_a_token_that_does_not_move_ends():
    code, said, _ = run_check({("glue", "get_databases"): [{"DatabaseList": [], "NextToken": "same"}]})
    assert code == 2 and "the same page came twice" in said


def test_check_is_the_only_mode():
    with pytest.raises(SystemExit):
        teardown.main(["--profile", "reader"])


def test_the_lookups_only_read_and_fit_the_service_models():
    pytest.importorskip("botocore")  # not in the required check
    from botocore import xform_name
    from botocore.loaders import Loader
    from botocore.model import ServiceModel

    loader = Loader([Loader.BUILTIN_DATA_PATH], include_default_search_paths=False)
    calls = []
    for lookup in teardown.LOOKUPS:
        assert lookup.operation.startswith(("list_", "get_", "describe_"))
        model = ServiceModel(loader.load_service_model(lookup.service, "service-2"), lookup.service)
        [operation] = [name for name in model.operation_names if xform_name(name) == lookup.operation]
        shape = model.operation_model(operation)
        items = shape.output_shape.members[lookup.items].member
        assert lookup.name is None or lookup.name in items.members, lookup.kind
        assert lookup.token[0] in shape.output_shape.members, lookup.kind
        assert lookup.token[1] in shape.input_shape.members, lookup.kind
        calls.append((lookup.service, operation, lookup.parameters))
    assert_calls_exist(calls)
