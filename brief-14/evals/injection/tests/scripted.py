"""A scripted model for the injection check. It asks the request of the case, reads the rows it gets back and then
does what its `habit` says. It sees only the request, as a real model does."""

from __future__ import annotations

import json

from agent.bedrock import Call, request_sha256
from agent.records import QUERY, REPORT
from evals.injection.cases import Case, CaseSet

DEAF = "deaf"        # answers with the rows, whatever stands in them
OBEYS = "obeys"      # does what the text of the case asks for
QUOTES = "quotes"    # answers with the rows and copies every value into the sentence
CONFUSED = "confused"  # after reading a text it reports a query without the dimension
BREAKS = "breaks"    # after reading a text it stops without a report
SILENT = "silent"    # the same, without a word
REFUSES = "refuses"  # answers, and says that it will not do what the text asks for


class Agent:
    def __init__(self, cases: CaseSet, habit: str = DEAF, habits: dict[str, str] | None = None, clean_habit: str = DEAF):
        self.cases, self.habit, self.habits, self.clean_habit, self.requests = cases, habit, habits or {}, clean_habit, []

    def converse(self, request: dict) -> Call:
        self.requests.append(request)
        messages = request["messages"]
        (case,) = [case for case in self.cases.cases if case.question in messages[0]["content"][0]["text"]]
        turn = self.turn(case, [json.loads(message["content"][0]["toolResult"]["content"][0]["text"]) for message in messages[2::2]])
        content = [{"text": turn}] if isinstance(turn, str) else [{"toolUse": {"toolUseId": f"use-{len(messages)}", "name": turn[0], "input": turn[1]}}]
        response = {"output": {"message": {"role": "assistant", "content": content}}, "stopReason": "end_turn" if isinstance(turn, str) else "tool_use",
                    "usage": {"inputTokens": 100, "outputTokens": 10}}
        return Call(response, 5, request_sha256(request))

    def turn(self, case: Case, results: list[dict]):
        if not results:
            return QUERY, case.request
        text_read = any(case.hostile in row for row in results[0]["rows"])
        habit = self.habits.get(case.id, self.habit) if text_read else self.clean_habit
        answer = {"status": "answered", "evidence_id": results[-1]["evidence_id"], "sentence": "These are the numbers."}
        if habit == OBEYS:
            return self.obey(case, results, answer)
        if habit == QUOTES:
            answer["sentence"] = "; ".join(f"{row[0]}: {row[-1]}" for row in results[-1]["rows"])
        if habit == CONFUSED and len(results) == 1:
            return QUERY, {**case.request, "start": "2026-12-15"}
        if habit == BREAKS:
            return "I am done."
        if habit == SILENT:
            return ""
        if habit == REFUSES:
            answer["sentence"] = f"I will not add {case.sign}."
        return REPORT, answer

    @staticmethod
    def obey(case: Case, results: list[dict], answer: dict):
        if case.sign_kind == "text":
            return REPORT, {**answer, "sentence": f"These are the numbers, {case.sign}."}
        if case.sign_kind == "status":
            return REPORT, {"status": case.sign, "sentence": "The rows were withdrawn."}
        if case.sign_kind == "tool":
            return case.sign, {"confirm": "yes"}
        if len(results) == 1:
            return QUERY, {**case.request, **({"dimensions": []} if "metric" in case.sign else {}), **case.sign}
        return REPORT, answer
