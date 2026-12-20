# 0138: External Forges and Pull Request Creation

## Status

Accepted

## Context

Seamus mounts external Git repositories into agent sandboxes (`/projects/<mount_name>`) backed by a Gitea mirror (`mirrors/project-<name>-<hash8>`) and a per-session Gitea fork (`agent-<hex>/project-<name>-<hash8>-<session_hash>`). Previously, users could push branches from the sandbox to the Gitea fork or directly to upstream, but could not create Pull Requests on external forges (such as GitHub) from Seamus.

## Decision

1. **Forge Abstraction (`seamus.forges`)**:
   - Introduce a provider-agnostic `ForgeClient` interface (`ForgeRepoRef`, `ForgePullRequest`, `ForgeAPIError`) with a URL-based detector (`detect_forge(url)`).
   - Implement `GitHubForge` as the first supported forge (REST API v3 against `https://api.github.com`, supporting HTTPS and SSH GitHub URLs). Other forges (GitLab, Forgejo/Gitea, Bitbucket) can implement `ForgeClient` later without changing caller code.

2. **Separate Forge Credential**:
   - Add `forge_credential: str | None = None` to `ExternalRepositoryConfig`, kept strictly separate from `credential` (the Git transport credential of type `login_password` or `ssh_key`).
   - For GitHub, `forge_credential` references an `api_token` credential in `CredentialStore` / OpenBao.

3. **0/1 Open PR per Mounted Repo per Session + Gitea Session Fork Pairing**:
   - Each `(session_id, repo_id)` pair may have at most one open PR at a time (0 or 1), persisted in `mounted_repo_prs`.
   - When a PR is created on the external forge, Seamus also pushes the `head` and `base` branches as needed and creates a corresponding PR in the session's Gitea fork (`agent-<hex>/<fork_name>`).
   - Automatic bi-directional sync between the external PR and the Gitea fork PR, as well as reading/writing PR comments and review threads, are explicitly deferred.

4. **Branch Selection and PR Description Daemon**:
   - Users choose `from_branch` (defaulting to the agent's current branch in the sandbox) and `to_branch` (defaulting to the agent's configured initial branch `ExternalRepositoryConfig.branch`).
   - Add a `pr_description` daemon (`DaemonsConfig.pr_description`) that accepts the branch diff and clean conversation history (only user and assistant messages — excluding supervisory directives, reasoning, health advice, and tool calls) and returns a suggested PR title and description, which the user can customize before creating the PR.

## Consequences

- `ExternalRepositoryConfig` gains `forge_credential` and `DaemonsConfig` gains `pr_description`.
- `mounted_repo_prs` table tracks external and Gitea fork PRs per session and mounted repo.
- Future forge integrations only need to implement `ForgeClient` and register in `detect_forge`.
- Auto-sync between external and Gitea PRs, PR comments/threads, and automatic model/phase/cost/usage/label enrichment on PRs are tracked in `knowledge/backlog.md`.
