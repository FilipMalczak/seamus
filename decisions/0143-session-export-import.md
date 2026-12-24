# 0143: Portable Session Export and Import

## Context

[0111: Session Transcript Export](./0111-session-transcript-export.md) introduced Markdown transcript export for PR descriptions, but operators also need to export and restore a **complete, runnable session** as a single portable file:

- **Tutorials & Demos**: Ship a self-contained session archive that anyone can import into their own Seamus instance to inspect or continue a walkthrough.
- **Enterprise Proof-of-Work & Audits**: Package the full record of an agent's work — every event, daemon call, tool invocation, checkpoint, usage ledger row, configuration, and workspace deliverable history — into a verifiable artifact.
- **Selective Backup & Migration**: Back up individual sessions or move them across Seamus instances without dumping the entire PostgreSQL + Gitea installation ([0098: State Dump and Restore](./0098-state-dump-and-restore.md)).

## Decision

1. **Single `.seamus.tar.gz` Archive with SHA-256 Manifest (`src/seamus/export/archive.py`)**:
   - `export_session_archive_bytes` packs all state needed to recreate a session into one gzipped tarball with a checksum-verified `manifest.json` (`format_version = 1`, `entries` mapping each member to its SHA-256 hex digest, `counts`, and source metadata).
   - **Included**:
     - `session.json`, `attempts.json`, `threads.json` (all Attempts, Threads, todos, active skills, pending waits, metadata, provenance, lineage, and `past_ids`).
     - `events.json` (`thread_events` including daemon answer bubbles, health signals/interventions, supervisory directives, tool calls, reasoning, text, plus `thread_comments`).
     - `external_checkpoints.json` (`thread_external_checkpoints` and `mounted_repo_prs` metadata).
     - `usage.json` (`llm_usage` rows).
     - `checkpoints.json` (`lg_checkpoints`, `lg_checkpoint_writes`, `lg_checkpoint_blobs`, and deduplicated `lg_blob_data` encoded in base64).
     - `credentials.json` (all `Credential` definitions referenced by `session.config` or any `attempt.config`, copied from `CredentialStore` or attempt snapshots).
     - `workspace.bundle` (`git bundle create ... --all` of the `session-{id}` repository, preserving all commits, branches, tags, `refs/seamus/attempts/*/tip`, `data/`, `artifacts/`, and `notes/`) plus `workspace_uncommitted.tar.gz` for any uncommitted changes in `data/` or `artifacts/`.
   - **Excluded**:
     - External mounted Git repositories (`/projects/*`) are **never** bundled; their `AgentConfig.repositories` and `thread_external_checkpoints` metadata are sufficient to provision and restore historical states.
     - OpenBao secret values are **never** resolved on export; `${secret(...)}` expressions in configs and `$secret` leaves in `credentials.json` remain un-resolved references.

2. **UUID Collision Handling & `Session.past_ids` Provenance**:
   - On import (`import_session_archive`), if the source `session_id` (and its attempt/thread IDs) does not collide with any existing active or archived session in SQL or Gitea, the original UUIDs are **preserved**.
   - If a collision is detected (e.g., importing into the same instance or importing a tutorial archive twice), fresh UUIDs are minted for the session, attempts, threads, and comments, all internal references (`head_attempt_id`, `parent_attempt_id`, `parent_thread_id`, `lg_checkpoints.thread_id`, `ATTEMPT_TRANSITION` metadata, and `refs/seamus/attempts/{id}/tip`) are remapped, and the original `session_id` is appended to `Session.past_ids` (`sessions.past_ids_json`). This preserves real provenance across chains of exports and imports.
   - Colliding `custom_name` values under the target agent receive a numeric suffix (`-2`, `-3`, ...).

3. **Credential Collision Policy**:
   - On import, each `Credential` in `credentials.json` is checked against the target `CredentialStore`:
     - If the credential `id` already exists on the target, the **existing target credential is kept** (never overwritten).
     - If missing, the credential is created with its exact `$literal` or `$secret` leaves.
   - If a `$secret` leaf points to an OpenBao path that does not exist on the target, `CredentialResolver` naturally reports `missing_secret`, behaving identically to normally created broken credentials.

4. **Recoverable External Repository Provisioning**:
   - After persisting the imported session, workspace, and SQL records, `import_session_archive` attempts to provision any configured `repositories` via `ExternalRepositoryManager.provision_session_working_copy`.
   - If provisioning fails (e.g., unreachable upstream or missing/broken secret), the imported session is **not** discarded: it is marked `SessionStatus.FAILED` and its head attempt `AttemptStatus.FAILED` with a clear `failure_reason`, and returned with a warning. The operator can then fix Vault secrets or reconfigure credentials via `update_session` (reviving the `FAILED` session via D3-A `RECONFIGURE`) and retry.

5. **Mid-Turn Safety on Import**:
   - Imported sessions never auto-resume an in-flight LLM turn: any thread that was `AWAITING_LLM` or `EXECUTING_TOOL` at export time is normalized to `AWAITING_USER` with `session.paused = True`.

6. **Transcript Derivation & UI Integration**:
   - `render_transcript_from_archive(archive_bytes, options)` derives the Markdown transcript directly from an exported archive without requiring a running Seamus server or database.
   - **UI**:
     - `ChatArea.tsx` renames `.transcript-export-btn` to `.session-export-btn` and opens the unified **Export Session** modal (`TranscriptExportModal.tsx`), which leads with **Download Archive (`.seamus.tar.gz`)** alongside **Markdown Transcript** generation. Both live and archived sessions are exportable (`GET /api/v-alpha/agent/{agent}/session/{session}/export` and `GET /api/v-alpha/archive/agent/{agent}/session/{session}/export`).
     - `Sidebar.tsx` adds a grayed **Import Session Archive** icon inside the agent-level `RowActionGroup` (sliders expando), opening `ImportSessionModal.tsx` (`POST /api/v-alpha/agent/{agent}/sessions/import`) where the operator picks/confirms the landing agent and uploads the archive.

7. **Deferred Follow-Up**:
   - A standalone **Session Archive Replay Tool** (animating a Seamus-like UI over time from an exported archive for PR documentation without running full Seamus) is out of scope and recorded in [backlog.md](../knowledge/backlog.md#deferred).

## Consequences

- Sessions are now portable across Seamus instances and selectively back-up-able as single checksummed files.
- `sessions` gains an additive `past_ids_json` column (`ALTER TABLE` idempotent upgrade).
- Both active and archived sessions can be exported, and Markdown transcripts remain derivable from the same archive representation.
