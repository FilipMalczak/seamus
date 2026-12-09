# 0100: Semantic Styling Contract for the Typed Credentials Tab


## Context


The Settings modal's **Credentials** tab (`ui/src/components/CredentialsTab.tsx`, presenting the typed credential layer from [0078-credentials-layer.md](./0078-credentials-layer.md)) was authored almost entirely with Tailwind utility classes (`p-2.5`, `rounded`, `border-zinc-800`, `space-y-2`, `grid grid-cols-2`, `text-xs`, `font-mono`, `flex items-center`, …). The Web UI does not ship Tailwind — it is not a dependency of `ui/package.json` and `ui/src/App.css` defines no utilities — so those class names resolved to nothing. The tab consequently rendered essentially unstyled: credential list items merged into one another, the type/status pills had no visual identity, and the create/edit form was an undifferentiated column of inputs.


## Decision


Adopt a dedicated semantic styling contract for the tab instead of loading a utility framework:

1. **`credentials-*` prefixed classes own the tab's visuals.** All rules live in one appended section of `ui/src/App.css` (`/* Typed Credentials Tab (0100) */`) and are scoped to identifiers (`.credentials-tab`, `.credentials-card`, `.credentials-item`, `.credentials-badge`, `.credentials-leaf-editor`, `.credentials-mode-toggle`, …). Existing primitives (`config-input`, `config-select`, `config-label`, `config-clear-btn`, `btn-primary`, `btn-secondary`, `alert-error`, `alert-success`) are reused rather than duplicated. Colors come only from the `:root` custom properties (`--bg-primary`, `--bg-secondary`, `--bg-tertiary`, `--border-color`, `--accent-primary`, `--accent-subtle`, `--text-primary`, `--text-secondary`, `--text-muted`, `--font-mono`), plus the established translucent status tints already used by the health UI.
2. **Structural regrouping into three delineated regions**: a header/toolbar band, a "Known credentials" card whose rows are separated items with a shaded header band, and a "Create / edit credential" card split into labeled Identity → Leaves → Actions sections. When archived credentials are shown they are grouped under an "Archived" sub-divider inside the list card while keeping their per-row `Archived` badge.
3. **Readability over decoration.** Statuses are humanized for display (e.g. `missing_secret` → "Missing secret") with the raw `status_reason` kept in a `title` tooltip; `ok` maps to `.is-ok`, other statuses to `.is-warn`, archived rows to `.is-archived`. The leaf editor gains a segmented secret/literal mode toggle and separated input rows. The field grid is two columns at ≥560px and collapses to one column below.
4. **Markup-only change.** Hooks, handlers, ordering, confirmation flow, and request payloads are untouched; the tab remains behaviorally identical.

Consequence for future work: the Credentials tab is styled through `credentials-*` semantic classes; new credential UI must extend that section rather than reintroduce utility-class strings, and Tailwind is not a supported styling mechanism in this UI.


## Consequences


- The Credentials tab is readable and clearly delineated again without adding a CSS framework or global overrides.
- The styling contract for credential UI is explicit and discoverable in one `App.css` section.
- No behavior, API, or payload impact; `CredentialPicker` and the surrounding `SettingsModal` remain unchanged.
- A regression suite (`ui/tests/credentialsTab.test.mjs`) can assert structure and interaction without depending on CSS class spellings for logic.
