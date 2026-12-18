# Focused Thread-Transition Separator

## Decision

Focused Chat transcript projection retains thread-transition messages and renders them as centered separators over a blue fading line, matching the existing developer-mode separator treatment. The pill contains a Sparkles icon, `Thread switched mode to`, and a colored mode-and-phase label. Focused separators omit thread names, thread links, and commit details. Other focus transcript filtering and the standard developer-mode separator remain unchanged.

## Rationale

Thread and mode changes provide useful context even in a distraction-reduced transcript, while thread identity and commit details are unnecessary operational information in the focused presentation.

## Consequences

- The focused transcript remains a presentation-only projection of shared stream messages and includes this one transition category in addition to ordinary user and assistant response text.
- The existing `ThreadTransitionInfo` payload supplies mode and phase presentation; no API or stream contract changes are required.
- The focus separator uses the shared thread-transition visual treatment and existing mode badge colors.

## Related

- [0127-03-SUPERSEDED-chat-focus-mode.md](./0127-03-SUPERSEDED-chat-focus-mode.md)
- [REQ-008](../knowledge/requirements.md#req-008-web-ui-with-navigation-tree-real-time-streaming--json-config-editor)
- [INV-096](../knowledge/invariants.md#inv-096-focus-mode-preserves-selection-mounts-and-transcript-projection)
