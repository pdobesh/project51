# Check results for the rule diagnoser

**Synthetic.** Every case is written by hand in the form the pipeline gives to `ops/diagnose_rules.py`. Nothing here
was measured. Tests: `tests/test_diagnoser.py`, `tests/test_diagnose_handler.py`.

The check results recorded on AWS are in `results/data-drills/evidence/`; `tests/test_diagnose_recorded.py` replays them.
