# 0078: Typed Credentials Layer (`config → credentials → secrets`)

- **Status**: Accepted
- **Date**: 2026-11-30
- **Related**: [0041-SUPERSEDED-openbao-secrets-vault-integration.md](./0041-SUPERSEDED-openbao-secrets-vault-integration.md), [0042-SUPERSEDED-mount-external-git-repositories.md](./0042-SUPERSEDED-mount-external-git-repositories.md), [0068-organization-and-session-gitea-layers.md](./0068-organization-and-session-gitea-layers.md), [0076-ui-config-modularization.md](./0076-ui-config-modularization.md), [INV-007](../knowledge/invariants.md#inv-007-scoped-resource-deletion-invariant), [INV-042](../knowledge/invariants.md#inv-042-in-memory-secret-evaluation-per-inference-version-watching-and-session-config-explosion)

## Context

Previously, `${secret(...)}` expressions were embedded directly inside `AgentConfig` (`InferenceConfig.api_key`, `ExternalRepositoryConfig.credentials`, and any other string field). Because `Session.config` is a deep copy of `AgentConfig`, secret references were duplicated across every session, lacked semantic typing (e.g. an SSH key vs. an API token), and caused `agent/config/config.json` to churn on every secret version rotation. Additionally, `ExternalRepositoryConfig.credentials` exposed an untyped string/secret path in repository configs before a governed in-sandbox Git authentication mechanism existed.

## Decision

Introduce an intermediate, typed **Credentials** layer (`config → credentials → secrets`) and migrate inference provider authentication to it:

1. **Stage 1 — Drop Legacy Git Credentials from Config**:
   - Remove `ExternalRepositoryConfig.credentials`, `MountedRepoInspectInfo.credentials_configured`, and `_resolve_credentials_sync` in `src/seamus/persistence/external_repo.py`.
   - External repositories are cloned anonymously for now; `ExternalRepositoryConfig._validate_url` rejects `@` (embedded userinfo) and `${` (template expressions).
   - Re-adding Git credentials via a governed in-sandbox Git RPC shim (and stripping Gitea admin credentials from `/projects/{mount}/.git/config`) is deferred to [backlog.md](../knowledge/backlog.md#git-credentials-and-in-sandbox-git-rpc-shim).

2. **Typed Credential Models & Tagged Leaves (`src/seamus/credentials/`)**:
   - Closed discriminated union of self-validating credential types: `api_token`, `login_password`, and `ssh_key`.
   - Leaves are tagged objects (`{"$literal": "..."}` or `{"$secret": {"path": "/...", "field": "..."}}`), never bare `${secret(...)}` template strings.
   - `exposure` policy (`never | use-only | readable`, defaulting to `never`) prepares for future OAuth/workload-identity derivation without special-casing types.
   - Credential IDs (`id`) are immutable slugs; deletion uses `archived: true` soft-delete via `POST /api/v-alpha/credentials/{id}/archive` (preserving [INV-007](../knowledge/invariants.md#inv-007-scoped-resource-deletion-invariant) and historical checkpoint reproducibility).
   - Persisted in the system repository at `credentials.json` (`schema_version: 1`) via `CredentialStore`.

3. **Strict Config Cutover & Unified Checkpoint Snapshots**:
   - `InferenceConfig.api_key` is replaced by `InferenceConfig.credential: str | None` (requiring type `api_token`); `${` is banned from all non-credential config fields.
   - Daemons (`naming`, `autocontinue`) inherit `session.config.inference.credential` when `provider.credential` is unset, removing `_resolve_daemon_api_key`.
   - `write_session_config_file` and `GitCheckpointSaver` write `agent/config/config.json` (credential IDs only) and `agent/config/credentials.json` (exploded credentials with version-pinned `$secret` leaves via `build_credential_snapshot`) together. Unresolvable secrets are marked `unresolved: true` rather than fabricating `version=1`.

4. **Non-Terminal Session Invalidation (`RunnabilityStatus`)**:
   - Missing or invalid credentials/secrets do not transition a session to terminal `SessionStatus.FAILED`. Instead, `CredentialResolver` derives `RunnabilityStatus` (`ok` vs `blocked`), `POST .../input` returns HTTP `409 Conflict` while blocked, `reload_session_runner` clears the stale graph, and sessions auto-recover once the credential or secret is repaired.

5. **UI & API**:
   - REST endpoints under `/api/v-alpha/credentials` (list, upsert, impact, test, archive).
   - `SettingsModal` adds a **Credentials** tab alongside the existing **Secrets** tab (both remain accessible).
   - `InferenceProviderFields` replaces masked `api_key` inputs with a shared `CredentialPicker` component.

## Consequences

- **Positive**: Clean separation between public config (`config.json`), operator-managed typed credentials (`credentials.json`), and administrative OpenBao secrets; single-place credential updates affect all referencing sessions; non-terminal blocking prevents transient key issues from killing sessions.
- **Follow-up**: Stage 3 Git credentials + in-sandbox Git RPC shim + `.git/config` credential removal are tracked under **Deferred** in [backlog.md](../knowledge/backlog.md).

