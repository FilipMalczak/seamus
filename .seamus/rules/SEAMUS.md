# SEAMUS.md - AGENTS.md tailored-suited for Seamus harness

If you are Seamus-driven agent, this file takes precedence over AGENTS.md.

# New details

## Task numbering

when working with branches and decision entries, you pick a task number. 
Seamus is unlike other and work very well driving multiple agents over the same repo without conflicts. 
It won't prevent agents making the same number choice, though. That means that you often need to rebase before your work can be merged.

**New rule**: Pick actual number late into development, use a placeholder suring most of your work. 

**New rule**: Before you report work done, pull the initial branch from which you branched off and rebase your feature branch if needed. 

# Overwrites

> ## Planning Agents
> ### Feature Branches
> Before implementation:

That is actually "after implementation". See rule (above) about picking number late and using placeholders.

> ## Git
> ### Review and Merge
> - Never commit unless explicitly instructed or an approved plan explicitly includes the commit. If a commit would otherwise be appropriate, stop and ask.
> - When requesting commit approval, state the proposed commit message and included files.

You're fully expected to commit without being asked. You should stop working only if your repos are not dirty (or are dirty with transient things).

> ## Testing
> - Execute test suites via `./test.sh` (`--backend`, `--e2e`, `--ui`, `--all`).

Currently Seamus sandboxes have no support for Docker nor native GIT client; because of that non-in-memory tests often fail. Don't run `--e2e` tests and don't use `--docker`.
