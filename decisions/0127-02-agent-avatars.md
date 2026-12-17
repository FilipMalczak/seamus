# 0127-02: UUID-Derived Agent Avatars

## Decision

Render each agent's avatar locally and deterministically from its immutable UUID using `python-avatars`. Serve the SVG through the Seamus API, derive its URL in the UI from the existing agent ID, and synchronize the same visual as a 256×256 PNG to that agent's Gitea organization whenever organization provisioning runs. Use bundled static SVGs for user and Seamus/bot message avatars. Agent avatars in the navigation tree and message bubbles share one CSS size token.

Generated SVGs are not persisted; the UUID is the single stable input and source of identity. The generator seeds a local RNG directly from UUID bytes, chooses a coherent archetype, and varies visual attributes without mutating Python's global random state. Team and Git-user avatars are not included until those identity types are introduced.

## Rationale

A shared deterministic identity across the sidebar, assistant messages, and Gitea organization makes agent mapping recognizable without external services or another persisted avatar source. Local rendering keeps the UI functional without third-party image requests.

## Consequences

- The backend depends on the pinned MIT-licensed `python-avatars` 1.4.1 package and CairoSVG for converting generated SVGs to Gitea-compatible PNG uploads.
- Agent avatar appearance is a stable function of UUID and generator implementation; changing the mapping or library version could change rendered output.
- Organization provisioning refreshes the organization logo, including when a session is moved to a target agent.
- The API exposes `GET /api/v-alpha/agent/{agent_id}/avatar.svg` as `image/svg+xml`.
