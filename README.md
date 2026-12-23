# project51: Briefs 11 to 15

Continuation of the lab series (Brief 10 is `project50`). Every brief has its own folder and its own
Claude Code session.

| Brief | Folder | Assignment |
|---|---|---|
| 11 | `brief-11/` | [BRIEF.md](brief-11/BRIEF.md) |
| 12 | `brief-12/` | [BRIEF.md](brief-12/BRIEF.md) |
| 13 | `brief-13/` | [BRIEF.md](brief-13/BRIEF.md) |
| 14 | `brief-14/` | [BRIEF.md](brief-14/BRIEF.md) |
| 15 | `brief-15/` | [BRIEF.md](brief-15/BRIEF.md) |

## Repository

One Git repository (`project51`, branch `main`) is shared by all five briefs.

| Shared document | What it holds |
|---|---|
| [CLAUDE.md](CLAUDE.md) | rules for the Claude Code sessions |
| [docs/lab-settings.md](docs/lab-settings.md) | AWS, GitHub and Terraform settings, taken from Brief 10 |
| [data-interfaces-v1.md](data-interfaces-v1.md) | event envelope, event types and fields |
| [reference-data-stack.md](reference-data-stack.md) | versions, limits, probes and the table of names |

- The session of a brief works and commits only in its own folder `brief-NN/` (no `git add -A`).
- The sessions share one checkout, so none of them switches the branch.
- The files in the root (`.gitignore`, `.github/`, `CLAUDE.md`, this README) are shared; the owner
  approves every change.
