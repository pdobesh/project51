"""tools/pr_comment.py with a fake `gh` and a fake `aws`."""

from __future__ import annotations

import json

import pytest

from tests.root_files import root_file
from tools import pr_comment

ACCOUNT = "111122223333"
MASK = ["--mask", str(root_file("tools/mask.py"))]


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("MASK_ACCOUNT_ID", ACCOUNT)  # mask.py runs as a process of its own
    return {"GITHUB_REPOSITORY": "pdobesh/project51", "GITHUB_RUN_ID": "77", "GITHUB_RUN_ATTEMPT": "2"}


class Services:
    def __init__(self, comments=(), queries=()):
        self.comments, self.queries, self.sent = list(comments), list(queries), []

    def __call__(self, command, text=None):
        if command[:2] == ["gh", "api"]:
            if "--method" not in command:
                return json.dumps([self.comments])
            self.sent.append((command[3], command[4], json.loads(text)["body"]))
            return "{}"
        if command[2] == "list-query-executions":
            start = int(command[command.index("--next-token") + 1]) if "--next-token" in command else 0
            answer = {"QueryExecutionIds": [str(i) for i in range(len(self.queries))][start:start + 2]}
            return json.dumps(answer | ({"NextToken": str(start + 2)} if start + 2 < len(self.queries) else {}))
        ids = command[command.index("--query-execution-ids") + 1:]
        return json.dumps({"QueryExecutions": [self.queries[int(i)] for i in ids]})


def query(minute: int, size: int, state="SUCCEEDED", kind="DML"):
    return {"StatementType": kind, "Statistics": {"DataScannedInBytes": size},
            "Status": {"State": state, "SubmissionDateTime": f"2026-12-23T12:{minute:02}:00+01:00"}}


def terraform(tmp_path, log, env, services, outcome="success", options=MASK):
    (tmp_path / "log").write_text(log, encoding="utf-8")
    return pr_comment.main([*options, "terraform", "--pr", "7", "--stack", "11-lake", "--outcome", outcome, "--log", str(tmp_path / "log")], env, services)


def test_a_plan_is_masked_and_posted(tmp_path, env):
    services = Services()
    log = f"  bucket = rl-data-raw-{ACCOUNT}-eu-north-1\n  id = rl-data-tools-a1b2c3d4e5\nPlan: 2 to add, 0 to change, 1 to destroy.\n"
    assert terraform(tmp_path, log, env, services) == 0
    [(method, path, body)] = services.sent
    assert (method, path) == ("POST", "repos/pdobesh/project51/issues/7/comments")
    assert body.startswith("<!-- brief-11:terraform:11-lake -->") and "**1 to destroy" in body
    assert ACCOUNT not in body and "a1b2c3d4e5" not in body


def test_a_long_log_is_masked_before_it_is_cut(tmp_path, env):
    services = Services()
    tail = ACCOUNT[-8:] + " " + "y" * (pr_comment.LOG_LIMIT - 9)  # the cut falls into the account ID
    assert terraform(tmp_path, "x " * 50 + ACCOUNT[:-8] + tail, env, services) == 0
    body = services.sent[0][2]
    assert "are left out" in body and ACCOUNT[-8:] not in body


def test_only_our_own_comment_is_updated(tmp_path, env):
    marker = "<!-- brief-11:terraform:11-lake -->"
    services = Services([
        {"id": 1, "user": {"login": "someone"}, "body": marker},
        {"id": 2, "user": {"login": pr_comment.BOT}, "body": "<!-- brief-11:terraform:12-ingest -->"},
        {"id": 3, "user": {"login": pr_comment.BOT}, "body": marker + "\nold"},
    ])
    assert terraform(tmp_path, "No changes. Your infrastructure matches the configuration.\n", env, services) == 0
    assert [sent[:2] for sent in services.sent] == [("PATCH", "repos/pdobesh/project51/issues/comments/3")]


def test_a_failed_plan_never_looks_like_a_good_one(tmp_path, env):
    services = Services()
    assert terraform(tmp_path, "No changes. x\nError: no\n", env, services, outcome="failure") == 0
    assert "The plan failed" in services.sent[0][2]


def test_nothing_is_sent_without_the_mask(tmp_path, env):
    services = Services()
    assert terraform(tmp_path, "x", env, services, options=["--mask", str(tmp_path / "missing.py")]) == 1
    assert services.sent == []


def test_the_log_cannot_leave_its_block_and_fits():
    text = pr_comment.fenced("````\n" + "x" * 100_000 + "\nthe end")
    assert text.startswith("`````text\n") and text.endswith("the end\n`````") and len(text) < 60_000
    assert pr_comment.fenced("a\n````\nb").startswith("`````text\n")


def test_the_queries_and_their_cost(tmp_path, env):
    mb = pr_comment.MB
    services = Services(queries=[
        query(20, 25 * mb + 1), query(18, 5), query(16, 99 * mb, "CANCELLED"), query(14, 0, kind="DDL"),
        query(12, 80 * mb, "FAILED"), query(9, 70 * mb), query(1, 70 * mb),  # the last two are older than the build
    ])
    results = {"results": [
        {"unique_id": "model.rl_data.fct_drill_runs", "status": "success"},
        {"unique_id": "test.rl_data.not_null_x.1a2b", "status": "pass"},
        {"unique_id": "test.rl_data.unique_`x`.1a2b", "status": "fail"},
    ]}
    (tmp_path / "run_results.json").write_text(json.dumps(results), encoding="utf-8")
    code = pr_comment.main([*MASK, "dbt", "--pr", "7", "--outcome", "failure", "--since", "2026-12-23T11:10:00Z",
                            "--mode", "slim", "--run-results", str(tmp_path / "run_results.json")], env, services)
    body = services.sent[0][2]
    billed = 26 + 10 + 99
    assert code == 0 and f"| 5 | {204 * mb + 6:,} | {billed} | {billed * mb / 1024**4 * 5:.5f} |" in body
    assert "**The build failed.**" in body and "`model.fct_drill_runs`: success" in body
    assert "1 of 2 passed" in body and "`test.unique_x`: not passed" in body


def test_a_build_without_results(tmp_path, env):
    services = Services()
    assert pr_comment.main([*MASK, "dbt", "--pr", "7", "--outcome", "failure", "--since", "2026-12-23T11:10:00Z",
                            "--mode", "", "--run-results", str(tmp_path / "none.json")], env, services) == 0
    assert "| 0 | 0 | 0 | 0.00000 |" in services.sent[0][2]


@pytest.mark.parametrize("pr", ["", "7/../8", "0", "-1"])
def test_a_wrong_number_is_refused(tmp_path, env, pr):
    services = Services()
    assert pr_comment.main([*MASK, "dbt", f"--pr={pr}", "--outcome", "x", "--since", "2026-12-23T11:10:00Z",
                            "--run-results", str(tmp_path / "x")], env, services) == 1
    assert services.sent == []
