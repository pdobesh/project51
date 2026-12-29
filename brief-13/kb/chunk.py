"""Split redacted Markdown documents into chunks (PLAN.md, phase 1 item 5 and phase 5 item 1).

The version name goes into every chunk_id. A change of the rules or of a number below therefore needs
a new name, otherwise the embedding cache would serve vectors of the old text.

| Version  | Splits at                                   | Limit (characters)       | heading_path and section        |
|----------|---------------------------------------------|--------------------------|---------------------------------|
| `c1`     | headings, then blocks (paragraph, code,     | 1,175 with the heading   | the headings above the text     |
|          | table)                                      | path                     |                                 |
| `fixed1` | every 1,175 characters, at white space;     | 1,175 with the title     | the section that holds most of  |
|          | at least 175 characters are repeated        |                          | the chunk's characters          |
| `para1`  | blocks, headings are ordinary blocks        | 1,175 with the title     | as in `fixed1`                  |
| `doc1`   | nothing, one chunk per document             | 24,000 with the title    | path = [title], section = ""    |

Rules shared by all versions:

* The search function returns at most 1,200 characters (D3), so only a `doc1` chunk is cut on return.
* Titan takes 8,192 tokens or 50,000 characters. Its tokenizer is not public. Code and tables have
  fewer characters per token than the average of 4.7, so `doc1` counts with 2.9 and stops at 24,000.
  `doc_chars_cut` says how much of a document was left out; the command prints how many were cut.
* Text starts with its context: the heading path in `c1`, the document title elsewhere. Otherwise `c1`
  alone would carry the title in every chunk, and the experiment would measure that and not the split.
* A document without a level 1 heading gets its title in that place. Text above the first heading then
  has the path [title] and the section "".
* Front matter is dropped. No other non-blank line is lost. A heading that has no text below it is
  kept as a line at the end of the text before it, because a chunk of headings alone answers nothing.
* A code block or a table is split only when it is over the limit by itself, between lines. The fence
  and the table header are repeated in every piece. (One exception: a block that fills a chunk to the
  last characters gives up its last lines to a heading or a rule that would otherwise stand alone.)
* An introduction ("...:" or one bold line) stays with the block below it, or with the first lines of
  a list that does not fit. Only an introduction of code or a table that fills a chunk may stand apart.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from kb import contract

LIMIT = 1_175
OVERLAP = 175
DOC_LIMIT = 24_000
MAX_HEAD = LIMIT // 2  # a longer heading path is shortened in the text, or no room is left for the body
TITLE_AT = -1
PATH_SEPARATOR = " > "
GAP = "\n\n"

_HEADING = re.compile(r"^ {0,3}(?P<marks>#{1,6})[ \t]+(?P<text>.*?)(?:[ \t]+#+)?[ \t]*$")
_FENCE = re.compile(r"^(?P<lead>[ \t]*(?:(?:[-*+]|\d+[.)]|>)[ \t]*)*)(?P<mark>`{3,}|~{3,})(?P<info>.*)$")
_DELIMITER_ROW = re.compile(r"^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$")
_FRONT_MATTER_KEY = re.compile(r"^(?:#.*|[\w.-]+\s*[:=].*)$")
_BOLD_LINE = re.compile(r"^(\*\*|__)[^\n]+\1$")
_LIST_ITEM = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s")

Place = tuple[tuple[str, ...], str]  # heading_path and section


@dataclass(frozen=True)
class Heading:
    level: int
    text: str
    line: str
    at: int  # index of the source line, TITLE_AT for a document title that is not a heading


@dataclass(frozen=True)
class Block:
    """A run of source lines that belongs together."""

    kind: str  # "text", "code", "table" or "heading"
    lines: tuple[str, ...]
    at: int = 0
    place: Place = ((), "")
    glue: str = ""  # "next" or "prev": the neighbour this block must not be separated from

    @property
    def text(self) -> str:
        return "\n".join(self.lines)

    @property
    def says_something(self) -> bool:
        """False for a horizontal rule and the like, which must not become a chunk by itself."""
        return any(char.isalnum() for char in self.text)


@dataclass
class Section:
    path: list[Heading]
    blocks: list[Block] = field(default_factory=list)

    @property
    def place(self) -> Place:
        path = tuple(heading.text for heading in self.path)
        return path, "" if self.path[-1].at == TITLE_AT else path[-1]


@dataclass
class Unit:
    """A block with the lines that must not be separated from it."""

    lead: list[Block]  # headings and introductions, which belong to the text below them
    main: Block
    tail: list[Block] = field(default_factory=list)  # rules and empty headings, which would be a chunk of nothing


@dataclass(frozen=True)
class Part:
    """A finished chunk before it gets its ID."""

    path: tuple[str, ...]
    section: str
    text: str


# --- reading Markdown -------------------------------------------------------------------------------


def source_lines(text: str) -> list[str]:
    """The lines of a document without front matter.

    Splits only at line feeds: str.splitlines() also breaks at characters that are legal inside a line.
    """
    lines = text.removeprefix("\ufeff").replace("\r\n", "\n").split("\n")
    mark = lines[0].rstrip()
    # The first line must look like a key, so that a document that opens with a horizontal rule stays whole.
    if mark in ("---", "+++") and len(lines) > 1 and _FRONT_MATTER_KEY.match(lines[1]):
        for number, line in enumerate(lines[1:], start=1):
            if line.rstrip() == mark:
                return lines[number + 1 :]
    return lines


def _closes(line: str, mark: str) -> bool:
    bare = line.strip(" \t>")
    return len(bare) >= len(mark) and set(bare) == {mark[0]}


def _code_end(lines: Sequence[str], start: int) -> int | None:
    """Index after the fenced block that opens at `start`, or None if no block opens there."""
    fence = _FENCE.match(lines[start])
    if not fence or (fence["mark"][0] == "`" and "`" in fence["info"]):
        return None
    for number in range(start + 1, len(lines)):
        if _closes(lines[number], fence["mark"]):
            return number + 1
    # Markdown lets an open block run to the end. A deeply indented one is more likely literal text, and
    # taking it for code would hide every later heading.
    return len(lines) if fence["lead"] in ("", " ", "  ", "   ") else None


def parse(lines: Sequence[str]) -> list[Block | Heading]:
    """Headings and blocks in reading order. Every non-blank line is in exactly one of them."""
    items: list[Block | Heading] = []
    paragraph: list[str] = []

    def flush(end: int) -> None:
        if paragraph:
            items.append(Block("text", tuple(paragraph), end - len(paragraph)))
            paragraph.clear()

    at = 0
    while at < len(lines):
        line = lines[at]
        code_end = _code_end(lines, at)
        heading = _HEADING.match(line)
        if code_end is not None:
            flush(at)
            items.append(Block("code", tuple(lines[at:code_end]), at))
            at = code_end
        elif heading and heading["text"]:
            flush(at)
            items.append(Heading(len(heading["marks"]), heading["text"], line, at))
            at += 1
        elif not line.strip():
            flush(at)
            at += 1
        elif "|" in line and at + 1 < len(lines) and "|" in lines[at + 1] and _DELIMITER_ROW.match(lines[at + 1]):
            flush(at)
            end = at + 2
            while end < len(lines) and lines[end].strip() and not _HEADING.match(lines[end]):
                if _code_end(lines, end) is not None:
                    break
                end += 1
            items.append(Block("table", tuple(lines[at:end]), at))
            at = end
        else:
            paragraph.append(line)
            at += 1
    flush(at)
    return items


def _sections(items: Sequence[Block | Heading], title: str) -> list[Section]:
    root = Heading(0, title, "", TITLE_AT)
    sections = [Section([root])]
    open_headings: list[Heading] = []
    for item in items:
        if isinstance(item, Heading):
            while open_headings and open_headings[-1].level >= item.level:
                open_headings.pop()
            open_headings.append(item)
            has_title = open_headings[0].level == 1 or open_headings[0].text == title
            sections.append(Section([*([] if has_title else [root]), *open_headings]))
        else:
            sections[-1].blocks.append(item)
    return sections


# --- packing blocks up to a limit -------------------------------------------------------------------


def _cut_line(line: str, first_room: int, room: int) -> Iterator[str]:
    """Cut one over-long line at the limit, moved back to a space so that no word is broken."""
    limit = first_room
    while len(line) > limit:
        at = line.rfind(" ", limit // 2, limit + 1)
        at = at if at > 0 else limit
        yield line[:at].rstrip()
        line = line[at:].lstrip()
        limit = room
    yield line


def _good_break(kind: str, before: str, after: str) -> bool:
    if kind == "table":
        return True
    if kind == "code":
        return not before.strip()
    return bool(_LIST_ITEM.match(after)) or before.rstrip().endswith((".", "!", "?"))


def _fill(lines: Sequence[str], kind: str, first_room: int, room: int, start_now: bool) -> list[list[str]]:
    """Group lines greedily. The first group has its own room and stays empty when nothing fits.

    With `start_now` it does not stay empty: the first line is cut to fit.
    """

    def size(group: Sequence[str]) -> int:
        return sum(len(line) + 1 for line in group) - 1

    groups: list[list[str]] = []
    group: list[str] = []
    limit = first_room
    pieces = [
        piece
        for number, line in enumerate(lines)
        for piece in _cut_line(line, first_room if start_now and number == 0 else room, room)
    ]
    for line in pieces:
        while size([*group, line]) > limit:
            at = len(group)
            for candidate in range(len(group), 0, -1):
                if size(group[:candidate]) < limit // 2:
                    break
                if _good_break(kind, group[candidate - 1], [*group, line][candidate]):
                    at = candidate
                    break
            groups.append(group[:at])
            group = group[at:]
            limit = room
        group.append(line)
    groups.append(group)
    first, *rest = groups
    return [first if any(line.strip() for line in first) else []] + [
        group for group in rest if any(line.strip() for line in group)
    ]


def _split(block: Block, first_room: int, room: int, start_now: bool) -> list[str]:
    """Pieces of one block that is too long. The first one may be "" when it does not fit."""
    lines, head, tail = block.lines, (), ()
    if block.kind == "table":
        head, lines = lines[:2], lines[2:]
    elif block.kind == "code":
        fence = _FENCE.match(lines[0])
        closed = len(lines) > 1 and _closes(lines[-1], fence["mark"])
        head, tail = lines[:1], lines[-1:] if closed else (fence["mark"],)
        lines = lines[1:-1] if closed else lines[1:]
    frame = sum(len(line) + 1 for line in (*head, *tail))
    if frame > room // 2:  # repeating such a header would leave no room for the rows
        lines, head, tail, frame = block.lines, (), (), 0
    start_now = start_now and first_room > 2 * frame  # else the first piece would be mostly frame
    groups = _fill(lines, block.kind, first_room - frame, room - frame, start_now)
    return ["\n".join((*head, *group, *tail)) if group else "" for group in groups]


def _introduces(block: Block) -> bool:
    """A paragraph that ends with a colon or is one bold line, such as "**What not to do**".

    Alone it says nothing, and a list without it can say the opposite of what its author meant.
    """
    text = block.text.strip()
    return block.kind == "text" and (text.endswith((":", ":**")) or bool(_BOLD_LINE.match(text)))


def _units(blocks: Sequence[Block]) -> list[Unit]:
    units: list[Unit] = []
    lead: list[Block] = []
    for block in blocks:
        belongs_above = block.glue == "prev" or not block.says_something
        if belongs_above and units and not lead:
            units[-1].tail.append(block)
        elif belongs_above or block.glue == "next" or _introduces(block):
            lead.append(block)
        else:
            units.append(Unit(lead, block))
            lead = []
    if lead and units:
        units[-1].tail.extend(lead)
    elif lead:
        units.append(Unit(lead[:-1], lead[-1]))
    return units


def _pack(blocks: Sequence[Block], room: int) -> list[list[tuple[str, Block]]]:
    """Chunk bodies as lists of (text, block the text came from), filled greedily in reading order."""
    bodies: list[list[tuple[str, Block]]] = []
    body: list[tuple[str, Block]] = []

    def size(some: Sequence[Block]) -> int:
        return sum(len(block.text) + len(GAP) for block in some)

    def free() -> int:
        return room - sum(len(text) + len(GAP) for text, _ in body)

    def flush() -> None:
        if body:
            bodies.append(list(body))
            body.clear()

    def place(block: Block, reserve: int = 0, introduced: bool = False) -> None:
        """Add one block and leave `reserve` characters after it."""
        length = len(block.text) + reserve
        # What stands above must not become a chunk by itself. For an introduction this holds only when
        # the block is text: code and tables that fit into a chunk stay whole.
        says_nothing = bool(body) and all(above.kind == "heading" or not above.says_something for _, above in body)
        tied = says_nothing or (introduced and block.kind == "text")
        if length > free() and length <= room and not tied:
            flush()
        if length <= free():
            body.append((block.text, block))
            return
        # The block is split. It starts in the space that is left, but not in a space so small that the
        # piece would say nothing.
        first_room = free() - reserve if free() - reserve >= room // 3 else 0
        for number, piece in enumerate(_split(block, first_room, room - reserve, tied and first_room > 0)):
            if number:
                flush()
            if piece:
                body.append((piece, block))

    for unit in _units(blocks):
        together = [*unit.lead, unit.main, *unit.tail]
        if size(together) - len(GAP) <= room:
            if size(together) - len(GAP) > free():
                flush()
            body.extend((block.text, block) for block in together)
            continue
        # When the block below is going to be split, its introduction moves on with the first piece.
        splits = len(unit.main.text) > room or (bool(unit.lead) and unit.main.kind == "text")
        if splits and size(unit.lead) + room // 3 > free():
            flush()
        for block in unit.lead:
            place(block)
        place(unit.main, size(unit.tail) if size(unit.tail) <= room // 2 else 0, introduced=bool(unit.lead))
        for block in unit.tail:
            place(block)
    flush()
    return bodies


# --- the four chunkers ------------------------------------------------------------------------------


def _chunk_by_headings(title: str, lines: Sequence[str]) -> list[Part]:
    sections = _sections(parse(lines), title)
    with_text = [section for section in sections if any(block.says_something for block in section.blocks)]
    shown = {
        heading.at
        for section in with_text
        if len(PATH_SEPARATOR.join(section.place[0])) <= MAX_HEAD
        for heading in section.path
    } | {TITLE_AT}

    # Headings that no path shows go into the text as a line, see the module docstring.
    kept: list[Section] = []
    waiting: list[Block] = []
    for section in sections:
        own = section.path[-1]
        line = [] if own.at in shown else [Block("heading", (own.line,), own.at, glue="prev")]
        if any(block.says_something for block in section.blocks):
            kept.append(Section(section.path, [*waiting, *line, *section.blocks]))
            waiting = []
        elif kept:
            kept[-1].blocks.extend([*line, *section.blocks])
        else:
            waiting.extend([*line, *section.blocks])
    waiting = [block for block in waiting if block.kind != "heading" or not _names(block.text, title)]
    if any(block.says_something for block in waiting):  # a document of headings only
        kept.append(Section(sections[0].path, waiting))

    parts: list[Part] = []
    for section in kept:
        path, name = section.place
        head = PATH_SEPARATOR.join(path)
        head = head if len(head) <= MAX_HEAD else head[: MAX_HEAD - 3].rstrip() + "..."
        for body in _pack(section.blocks, LIMIT - len(head) - len(GAP)):
            parts.append(Part(path, name, head + GAP + GAP.join(text for text, _ in body)))
    return parts


def _with_paths(items: Sequence[Block | Heading], title: str) -> list[Block]:
    """The document as a flat list of blocks, headings included, each with the place it stands in."""
    blocks: list[Block] = []
    for section in _sections(items, title):
        own = section.path[-1]
        if own.at != TITLE_AT:
            blocks.append(Block("heading", (own.line,), own.at, section.place, "next"))
        blocks.extend(Block(block.kind, block.lines, block.at, section.place) for block in section.blocks)
    return blocks


def _main_place(weights: Sequence[tuple[Place, int]]) -> Place:
    """The place with the most characters, the earliest one on a tie.

    The section where a chunk merely starts would often name a heading of which the chunk holds one line.
    """
    totals: dict[Place, int] = {}
    for place, weight in weights:
        totals[place] = totals.get(place, 0) + weight
    return max(totals, key=lambda place: totals[place])


def _names(line: str, title: str) -> bool:
    heading = _HEADING.match(line)
    return bool(heading) and heading["text"] == title


def _titled(title: str, body: str) -> str:
    """Put the title first, unless the body starts with it as its own heading."""
    return body if _names(body.split("\n", 1)[0], title) else title[:MAX_HEAD] + GAP + body


def _chunk_by_paragraphs(title: str, lines: Sequence[str]) -> list[Part]:
    parts: list[Part] = []
    for body in _pack(_with_paths(parse(lines), title), LIMIT - len(title[:MAX_HEAD]) - len(GAP)):
        path, name = _main_place([(block.place, len(text)) for text, block in body])
        parts.append(Part(path, name, _titled(title, GAP.join(text for text, _ in body))))
    return parts


def _chunk_by_size(title: str, lines: Sequence[str]) -> list[Part]:
    room = LIMIT - len(title[:MAX_HEAD]) - len(GAP)
    line_places: dict[int, Place] = {}
    for block in _with_paths(parse(lines), title):
        line_places.update((block.at + offset, block.place) for offset in range(len(block.lines)))
    spans: list[tuple[int, int, Place]] = []
    start = 0
    for number, line in enumerate(lines):
        if number in line_places:
            spans.append((start, start + len(line), line_places[number]))
        start += len(line) + 1

    text = "\n".join(lines)
    words = [
        (at, min(at + room, match.end()))
        for match in re.finditer(r"\S+", text)
        for at in range(match.start(), match.end(), room)
    ]
    parts: list[Part] = []
    first = 0
    while first < len(words):
        begin = words[first][0]
        last = first
        while last + 1 < len(words) and words[last + 1][1] - begin <= room:
            last += 1
        end = words[last][1]
        path, name = _main_place(
            [(place, min(stop, end) - max(start, begin)) for start, stop, place in spans if start < end and stop > begin]
        )
        parts.append(Part(path, name, _titled(title, text[begin:end])))
        if last + 1 == len(words):
            break
        following = last + 1
        while following - 1 > first and end - words[following][0] < OVERLAP:
            following -= 1
        first = following
    return parts


def _whole_body(title: str, lines: Sequence[str]) -> tuple[str, int]:
    """The document text up to the limit, and the number of characters left out."""
    text = "\n".join(lines).strip()
    room = DOC_LIMIT - len(title[:MAX_HEAD]) - len(GAP)
    if len(text) <= room:
        return text, 0
    at = text.rfind("\n", room // 2, room + 1)
    kept = text[: at if at > 0 else room].rstrip()
    return kept, len(text) - len(kept)


def _chunk_whole(title: str, lines: Sequence[str]) -> list[Part]:
    body, _ = _whole_body(title, lines)
    return [Part((title,), "", _titled(title, body))] if body else []


CHUNKERS: dict[str, Callable[[str, Sequence[str]], list[Part]]] = {
    "c1": _chunk_by_headings,
    "fixed1": _chunk_by_size,
    "para1": _chunk_by_paragraphs,
    "doc1": _chunk_whole,
}


def _title(document: dict) -> str:
    return document["title"].strip() or document["doc_id"].rsplit("/", 1)[-1]


def doc_chars_cut(document: dict, text: str) -> int:
    """Characters of this document that `doc1` leaves out, 0 when it fits."""
    return _whole_body(_title(document), source_lines(text))[1]


def chunk_document(document: dict, text: str, chunker: str = "c1") -> list[dict]:
    """The chunk records of one document. Nothing but the document and the version decides the result."""
    if chunker not in CHUNKERS:
        raise ValueError(f"unknown chunker {chunker!r}, known: {', '.join(CHUNKERS)}")
    title, lines = _title(document), source_lines(text)
    if all(_names(line, title) or not any(char.isalnum() for char in line) for line in lines):
        return []  # the title alone answers nothing
    return [
        {
            "chunk_id": contract.chunk_id(document["doc_id"], position, part.text, chunker),
            "doc_id": document["doc_id"],
            "position": position,
            "heading_path": list(part.path),
            "section": part.section,
            "text": part.text,
            "est_tokens": contract.est_tokens(part.text),
            "chunker": chunker,
            "model_id": contract.MODEL_ID,
            "doc_type": document["doc_type"],
            "trust": document["trust"],
            "collection": document["collection"],
            "title": document["title"],
            "git_sha": document["git_sha"],
            "doc_content_sha256": document["content_sha256"],
        }
        for position, part in enumerate(CHUNKERS[chunker](title, lines))
    ]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m kb.chunk", description="Split the collected documents.")
    # The choice of the experiment of 2026-12-29 (kb/results/experiment-db32e6a52c10.json).
    parser.add_argument("--chunker", choices=list(CHUNKERS), default="doc1")
    parser.add_argument("--out", type=Path, default=contract.CHUNKS)
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")

    records: list[dict] = []
    empty: list[str] = []
    cut: list[str] = []
    documents = sorted(contract.read_ndjson(contract.DOCUMENTS), key=lambda document: document["doc_id"])
    for document in documents:
        text = (contract.DOCS / document["doc_id"]).read_bytes().decode("utf-8")
        chunks = chunk_document(document, text, args.chunker)
        records.extend(chunks)
        if not chunks:
            empty.append(document["doc_id"])
        if args.chunker == "doc1" and doc_chars_cut(document, text):
            cut.append(document["doc_id"])
    contract.write_ndjson(args.out, records)

    tokens = sum(record["est_tokens"] for record in records)
    print(f"{args.chunker}: {len(documents)} documents, {len(records)} chunks, about {tokens} tokens -> {args.out}")
    if args.chunker == "doc1":
        print(f"documents cut at {DOC_LIMIT} characters: {len(cut)}")
    for label, names in (("cut", cut), ("no chunk, the document has no text", empty)):
        for name in names:
            print(f"  {label}: {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
