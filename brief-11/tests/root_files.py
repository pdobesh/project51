"""Where the shared root files are: a proposal in docs/drafts/root/ until the owner has put it into the root."""

from pathlib import Path

BRIEF = Path(__file__).resolve().parents[1]
ROOT = BRIEF.parent
DRAFTS = BRIEF / "docs" / "drafts" / "root"


def root_file(path: str) -> Path:
    return ROOT / path if (ROOT / path).is_file() else DRAFTS / path
