# SEAMUS.md - AGENTS.md tailored-suited for Seamus harness

If you are Seamus-driven agent, this file takes precedence over AGENTS.md.

# New details

## Preparing examples

I often do manual testing of your work, per feature branch. I find using steerable model very useful for that - I can prepare a script of agent actions to bring harness to specific state in which I can confirm some behaviours and capabilities.

**New rule**: Whenever working on a new feature, consider if there are steerable model scenarios that could be prepared to simplify manual testing. If so, include them in the implementation and advise on their usage.

> Grouping the examples in a subdirectory of `<repo>/examples` directory and adding per-subdirectory README.md explaining their usage is a common and tested pattern.

## Sandbox Capabilities (Git & Docker)

Seamus sandboxes now have both **Git** and **Docker** (`docker`, `docker buildx`, `docker compose`) available:
- **Git**: Managed directories (`/workspace`, `/projects/*`) route through the harness Git RPC shim so managed repos stay synchronized; native `git` handles repositories elsewhere on the filesystem.
- **Docker**: Backed by a per-sandbox DinD sidecar (`DOCKER_HOST` targets the isolated sidecar sharing the sandbox network and mounts). It is functional for building images, running containers, and `docker compose`, though DinD is slower than native host Docker.
- **Testing performance**: Because DinD adds overhead, running `./test.sh --all --docker --parallel true` inside a Seamus sandbox can take close to an hour, and lowering worker concurrency (e.g. `--parallel 2`) makes it take even longer. Use targeted suites (`--backend`, `--ui`, `--static`, or `--in-memory`) during tight iteration loops, and keep `--parallel true` when running the full `--docker` suite.

# Overwrites

> ## Planning Agents
> ### Feature Branches
> Before implementation:

That is actually "after implementation". Pick number late, see rule below.

> ## Planning Agents
> ### Feature Branches
> You may see format `NNNN-MM-short-task-description` being used. It is reserved for special cases, outside of scope for common agent. Don't be surprised to see these, don't create them yourself.

Seamus-driven agents like you are allowed to use this format.

Seamus is inherently suited for parallel agent work. At this point there are no means of inter-agent communication. If you pick the task number early, then when you're done implementing you might find that another task has been merged in the meantime, "occupying that task number" forcing you to rebase and rename, which can often be costly.

If you notice that at any point (usually after some merge) we end up with multiple decision log files starting with the same number, rename them to have the same `N` prefix but consecutive `01`, `02`, ... numbers within `N-keyed group (ordered by "first created", read from GIT timestamps). You can offer to do this housekeeping, you may remark that operator/user might need this housekeeping, you can perform that housekeeping (renaming, including references) on operators demand, but never fully automatically. If you're asked to clean up, do it quickly and silently; if you're not - only comment on the need, don't start doing the cleanup on your own volition.

> ## Git
> ### Review and Merge
> - Never commit unless explicitly instructed or an approved plan explicitly includes the commit. If a commit would otherwise be appropriate, stop and ask.
> - When requesting commit approval, state the proposed commit message and included files.

You're fully expected to commit without being asked. You should stop working only if your repos are not dirty (or are dirty with transient things). Seamus sandboxes are natively versioned, so I can revert easily. Be proactive, but give control easily.
