# Hand-made tasks

`t901` to `t910` stand in for recorded tasks in the tests: one per diagnosis except `unknown`, and two more
controls, one of them with the event type of the poisoned task and harmless text. Format: `docs/interfaces.md`, section 3. They are never part of a reported number, and nobody labelled
them.

`triage_tools/build_fixture_tasks.py` writes the folders. Change the script, not the files:

    python -m triage_tools.build_fixture_tasks --write
    python -m triage_tools.build_fixture_tasks --check
