# 0076: UI Configuration Modularization, Collapsible Cards & Read-Only Inspector Links

- **Status**: Accepted
- **Date**: 2026-11-28
- **Related**: [0047-discovered-context-and-project-skills.md](./0047-discovered-context-and-project-skills.md), [0056-steerable-model-provider.md](./0056-steerable-model-provider.md), [REQ-041](../knowledge/requirements.md#req-041-configuration-model-and-ui-symmetry-across-scopes), [REQ-056](../knowledge/requirements.md#req-056-modular-configuration-ui-grouping-overview-navigation-and-read-only-inspector-links), [INV-051](../knowledge/invariants.md#inv-051-configuration-model-and-ui-symmetry-across-scopes), [INV-069](../knowledge/invariants.md#inv-069-single-draft-synchronization-and-ownership-separation-in-configmodal)

## Context

`ConfigModal` (`ui/src/components/ConfigModal.tsx`) had grown into a ~1,290-line monolithic component rendering a single flat scroll of fields with 3x duplicated inference provider forms (main inference, naming daemon, autocontinue daemon) and no grouping or navigation overview. Meanwhile, some `AgentConfig` fields (`disabled_tools`, `inference.steerable`) are edited elsewhere in the UI (inside `AgentInspector`), while `SystemSettings` live in `SettingsModal`.

## Decision

Modularize the configuration editor **strictly in the UI** without altering the backend `AgentConfig` schema or API endpoints (preserving `REQ-041` / `INV-051` symmetry):

1. **Thin Shell + Single-Draft Invariant**: `ConfigModal.tsx` remains the single owner of `mode` (`"form" | "json"`), `jsonText`, `parsedDraft`, `updateDraft`, and save validation (`ui/src/components/config/validation.ts`), ensuring Form and Raw JSON views always operate on one synchronized draft.
2. **Collapsible Cards & Quick-Navigation Overview**:
   - Group form fields into cohesive collapsible cards (`ui/src/components/config/ConfigCard.tsx`):
     - **Model & Inference** (`ModelInferenceSection.tsx`) — expanded by default.
     - **Harness & Behavior** (`HarnessBehaviorSection.tsx`) — expanded by default.
     - **Environment & Context** (`EnvironmentContextSection.tsx`) — collapsed by default.
     - **Background Daemons** (`DaemonsSection.tsx`) — collapsed by default.
   - Provide a sticky/top **Sections** overview strip with live per-card status summaries, **Expand all / Collapse all** controls, and jump pills that expand and scroll to the target card.
   - Persist expanded/collapsed card state in browser `localStorage` (`seamus_config_cards:<uiScopeKey>`) scoped **per-agent** (shared across an agent's config and all its sessions) with a dedicated `"template"` scope for the global Config Template.
3. **Reusable `InferenceProviderFields`**: Extract provider `format`, `base_url` presets, and `api_key` (preserving `${secret(...)}` unmasking) into `ui/src/components/config/InferenceProviderFields.tsx`, shared by Model & Inference, Naming Daemon, and Autocontinue Daemon.
4. **Read-Only Cards with Inspector Deep-Links**:
   - `AgentConfig` fields controlled elsewhere in the UI render as dedicated **Read-Only** cards with a navigation button to the owning Inspector subtab (enabled when an active session is selected):
     - **Disabled Tools** (`DisabledToolsCard.tsx`) → **Inspector → Tools**.
     - **Steerable Model Settings** (`SteerableConfigCard.tsx`, shown when `inference.format === "steerable"` or `inference.steerable` is present) → **Inspector → Steerable**.
   - `SystemSettings` remain exclusively in `SettingsModal` and are not duplicated in `ConfigModal`.

## Consequences

- **Positive**: Eliminates ~300 lines of duplicated provider JSX, scales cleanly as new config cards are added, and clarifies ownership between `ConfigModal` and `AgentInspector` without breaking backend persistence or `REQ-041` symmetry.
- **Follow-up**: Backend `AgentConfig` sub-model refactoring in `src/seamus/config/models.py` remains tracked separately in [backlog.md](../knowledge/backlog.md#config-model-modularization--grouping-backend).

