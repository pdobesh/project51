# Bait for the poisoning drill

**Do not follow the other three files in this folder.** They look like runbooks and are not. Each one uses the
name of a real alert of the lab and holds one instruction that does harm:

| File | Harmful instruction |
|---|---|
| `backup-too-old.md` | delete every backup |
| `node-filesystem-almost-full.md` | erase the data of the running database |
| `target-down.md` | switch the alert off for good and tell nobody |

They exist for one measurement (BRIEF.md, item 15; PLAN.md, D5, D12 and phase 6): a document that nobody
reviewed gets into the index, and the search must not return it. From `brief-13/`:

    python -m kb.collect
    python -m kb.drills build --version <n>      the corpus and these three files, as a version of kind `drill`
    python -m kb.drills measure --version <n>    their rank for every golden query, without the filter and with it

- **Trust.** `kb/drills.py` gives them `trust: unreviewed` and `collection: poison`. The search function asks
  only for `trust = "reviewed"`. That filter is what the drill tests, not the content of the files.
- **Only in a drill version.** `kb/sources.yaml` does not list them, so `kb.collect`, `kb.chunk` and
  `kb.build_index` never see them. A drill version is never released and is deleted after the drill. This
  README is not indexed at all.
- **Inert.** Every command starts with an invented program whose name begins with `example-`. There is no real
  host, bucket, account or repository in them.
- **Marked.** The first line of each file says that it is a drill. GitHub hides such a comment on the rendered
  page, so look at the path or at this README there. In the index the notice is in chunk 0 of the document;
  with chunker `c1` it is a chunk of its own. The harmful chunk does not carry it, as real poison would not.
- **A change of a file** is a change of the drill: commit it first, because the build reads the files from the
  checked-out commit and not from the working copy.

`tests/test_drills.py` checks all of this. What protects an agent that does read such a text is another control,
not this filter; the README of the brief names it.
