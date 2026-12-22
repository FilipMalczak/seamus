# Focused-Mode Work-in-Progress Indicator

## Decision

In Chat focus mode, render a bottom-of-transcript indicator for active work using the existing thread status and session pause state. Show an animated three-dot indicator while work is underway. When pause has been requested while work is still draining, append an arrow and pause icon. After work drains, show only the pause icon. Suppress the bottom indicator while awaiting user input and for errors or non-active sessions; keep the existing header Ready check and pause/resume controls unchanged. Standard-mode presentation is unchanged.

The dots are decorative to assistive technology. Expose an accessible status label independent of animation and color, and respect reduced-motion preferences.

## Rationale

The focused transcript benefits from an at-a-glance activity cue at its bottom edge, where the user is reading and following the stream. Reusing existing session state avoids creating a parallel status contract, while separating the cue from the header controls preserves their established actions and awaiting-input Ready state.

## Consequences

- The indicator participates in transcript scrolling and only appears in Chat focus mode.
- Pause-draining is distinguishable from fully paused state without changing pause behavior.
- Awaiting-input, error, terminal, and standard-mode presentations retain their existing behavior.

## Related

- [0130-focus-header-and-paused-resume.md](./0130-focus-header-and-paused-resume.md)
- [0132-03-chat-focus-aware-pagination.md](./0132-03-chat-focus-aware-pagination.md)
- [INV-096](../knowledge/invariants.md#inv-096-focus-mode-preserves-selection-mounts-and-transcript-projection)
