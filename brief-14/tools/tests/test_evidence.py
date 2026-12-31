"""The two tools that save the evidence of the demo and of the switch. No AWS."""

import json

import pytest

from agent import ask
from agent.records import Transcript
from tools import gateway_log

ACCOUNT = "111122223333"


def test_the_transcript_is_saved_masked(tmp_path):
    run = Transcript(question="q?", as_of="2027-01-05", session_id="ask-0123456789abcdef", ending="disabled",
                     detail=f"arn:aws:iam::{ACCOUNT}:role/x")
    path = ask.save(run, "rl-data-agent", "gateway", tmp_path)
    document = json.loads(path.read_text(encoding="utf-8"))
    assert document["transcript"]["ending"] == "disabled" and ACCOUNT not in path.read_text(encoding="utf-8")


class Logs:
    def __init__(self, messages):
        self.messages = messages

    def start_query(self, **_):
        return {"queryId": "1"}

    def get_query_results(self, queryId):  # noqa: N803
        return {"status": "Complete", "results": [[{"field": "@message", "value": value}] for value in self.messages]}


@pytest.mark.parametrize("session", ["", "/s"])  # the live log of 2026-12-30 names no session
def test_the_callers_are_counted_by_role(tmp_path, capsys, monkeypatch, session):
    events = [{"decision": "ALLOW", "principal": f"arn:aws:sts::{ACCOUNT}:assumed-role/rl-data-agent{session}", "determining_policies": [], "reason": None}]
    monkeypatch.setattr(gateway_log, "read_events", lambda logs, since, wanted: events)
    assert gateway_log.main(["--since", "2027-01-05T18:00:00Z", "--calls", "1", "--save"], logs=Logs([]), folder=tmp_path) == 0
    saved = next(tmp_path.glob("gateway-*.json")).read_text(encoding="utf-8")
    assert '"rl-data-agent ALLOW"' in saved and ACCOUNT not in saved + capsys.readouterr().out


def test_a_time_without_a_zone_is_refused(capsys):
    assert gateway_log.main(["--since", "2027-01-05T18:00:00", "--calls", "1"], logs=Logs([])) == 1
    assert "time zone" in capsys.readouterr().err


def test_fewer_decisions_than_calls_is_not_evidence(capsys, monkeypatch):
    monkeypatch.setattr(gateway_log, "read_events", lambda logs, since, wanted: [])
    assert gateway_log.main(["--since", "2027-01-05T18:00:00Z", "--calls", "2"], logs=Logs([])) == 1
    assert "INCOMPLETE: 0 decisions for 2 calls" in capsys.readouterr().err
