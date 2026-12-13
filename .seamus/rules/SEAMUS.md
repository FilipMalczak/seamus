# SEAMUS.md - AGENTS.md tailored-suited for Seamus harness

If you are Seamus-driven agent, this file takes precedence over AGENTS.md.

# New details

## Task numbering

When working with branches and decision entries, you pick a task number. 
Seamus is unlike other and work very well driving multiple agents over the same repo without conflicts. 
It won't prevent agents making the same number choice, though. That means that you often need to rebase before your work can be merged.

**New rule**: Pick actual number late into development, use a placeholder during most of your work. 

**New rule**: Before you report work done, pull the initial branch from which you branched off and rebase your feature branch if needed. 

## Preparing examples

I often do manual testing of your work, per feature branch. I find using steerable model very useful for that - I can prepare a script of agent actions to bring harness to specific state in which I can confirm some behaviours and capabilities.

**New rule**: Whenever working on a new feature, consider if there are steerable model scenarios that could be prepared to simplify manual testing. If so, include them in the implementation and advise on their usage.

> Grouping the examples in a subdirectory of `<repo>/examples` directory and adding per-subdirectory README.md explaining their usage is a common and tested pattern.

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
