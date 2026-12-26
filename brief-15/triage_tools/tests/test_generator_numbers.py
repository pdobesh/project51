"""The note numbers of Brief 12's generator must not look like an AWS account ID to the leak check.

The range is read from the source of the generator, not imported: package names repeat between briefs.
"""

from __future__ import annotations

import re
from statistics import median

from triage_tools import assemble, leak, record_drills
from triage_tools.readers import ColumnRows

GENERATOR = record_drills.BRIEF_12 / "tools" / "make_batch.py"


def recorded(numbers: list[int]) -> dict:
    """The entry of evidence.json for a column with these numbers, made by the code that records it."""
    middle = median(numbers)
    spread = median(abs(number - middle) for number in numbers)
    rows = ColumnRows("00000000-0000-0000-0000-000000000000",
                      {"row_count": len(numbers), "null_count": 0, "median": str(middle), "spread": str(spread)},
                      {"batches": 5, "null_rate": "0", "median": str(middle), "spread": str(spread)}, [])
    return assemble.column(rows, "note_number", "number", ["synthetic_note"], {"synthetic_note": len(numbers)})


def test_the_recorded_median_of_note_numbers_is_not_private_data():
    source = GENERATOR.read_text(encoding="utf-8")
    [exponent] = re.findall(r"first = self\.rng\.randrange\(1, 10\*\*(\d+)\)", source)
    [notes] = re.findall(r"(?m)^NOTES = (\d+)$", source)
    # The first and the last number that the generator can draw as the start of a batch.
    for first in (1, 10 ** int(exponent) - 1):
        entry = recorded([first + i for i in range(int(notes))])
        assert leak.private_data(entry, "note_number") == []

    refused = leak.private_data(recorded([111122223333] * int(notes)), "note_number")
    assert "note_number.median: holds private data (account-id)" in refused
