# 0079: Out-of-the-Box Default Config Template and Credentials

- **Status**: Accepted
- **Date**: 2026-11-30
- **Related**: [0078-credentials-layer.md](./0078-credentials-layer.md), [abstractions.md](../knowledge/abstractions.md)

## Context

Fresh Seamus installations previously seeded only the `openrouter` `api_token` credential (when `ConfigTemplateStore._load_from_environment()` ran) and initialized `config-template.json` with `openai/gpt-oss-120b`, `mode: "plan"`, `artifacts_implementation: "seamus"`, and no mounted repositories. Spinning up Seamus on a new machine required manually re-creating the active development config template and GitHub credential, leaving only OpenBao secrets to be populated.

## Decision

Align fresh-installation seeding in `CredentialStore._load_initial()`, `ConfigTemplateStore._load_from_environment()`, and `.env.template` with the active Seamus instance configuration:

1. **Seeded Credentials (`src/seamus/credentials/store.py`)**:
   - `build_default_credentials()` defines the two default credentials:
     - `openrouter` (`api_token`): `$secret` at `/api-key/inference/openrouter` (`field: "value"`), or `$literal` if `OPENROUTER_API_KEY` is provided as a literal in the environment.
     - `github-seamus` (`login_password`): `$literal` username `filip.malczak` and `$secret` password at `/github/pat/seamus` (`field: "value"`).
   - `CredentialStore._load_initial()` seeds and persists `credentials.json` on first run when no `credentials.json` exists in the system repository.
   - `ConfigTemplateStore._load_from_environment()` ensures both default credentials are present in `CredentialStore` if missing.

2. **Seeded Config Template (`src/seamus/config/template.py`, `.env.template`)**:
   - `model_name`: `deepseek/deepseek-v4.1-flash-1017` (also updated in `.env.template` `OPENROUTER_MODEL`).
   - `mode`: `chat`.
   - `artifacts_implementation`: `none`.
   - `repositories`: mounts `https://github.com/FilipMalczak/seamus` (`id: "df4a09ec"`, `branch: "master"`, `credential: "github-seamus"`).
   - `daemons.naming.model`: `openai/gpt-oss-20b`; `daemons.autocontinue.model`: `openai/gpt-oss-120b`.
   - `AgentConfig` Pydantic model defaults remain unchanged so unit tests and direct programmatic instantiations do not unexpectedly mount external repositories.

## Consequences

- **Positive**: A fresh Seamus deployment boots with the full working config template and typed credentials out of the box; only the two referenced OpenBao secrets (`/api-key/inference/openrouter` and `/github/pat/seamus`) need to be populated.
- **Note**: Existing deployments with persisted `_system/config-template.json` and `_system/credentials.json` are unaffected.

