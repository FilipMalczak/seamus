# 0082: Auto-Growing Composer, Content-Aware Height Cap, and Expand Toggle

Date: 2026-12-01
Status: Accepted

## Context

The chat composer (`ChatArea`'s `.composer-textarea`) was a fixed two-row box (`rows={2}`). The accompanying `max-height: 120px` was inert, because a `resize: none` textarea with no explicit `height` never grows past its `rows`. In practice a long prompt scrolled inside two visible lines: users composing multi-paragraph instructions, code snippets, or structured prompts could see only a sliver of their own draft and had to arrow-key through it blind.

Requirements from the request:

1. The field must grow with the draft up to roughly 8–10 lines, then scroll.
2. An explicit **expand** control that makes the field considerably bigger is welcome but not mandatory.
3. Behaviour must degrade to the previous fixed-row field where no layout metrics are available.

## Decision

1. **Height is planned in JavaScript, not clamped in CSS**:
   - New pure module `ui/src/utils/composer.ts` owns every sizing decision:
     - `parseCssPixels` — resolves a computed CSS length to px and rejects unitless multipliers and keywords, so `line-height: 1.4` is never misread as `1.4px`.
     - `measureComposerMetrics` — reads the resolved line box, padding, border, and `scrollHeight` from a live element; returns `null` when the element has no layout (detached, hidden, or a headless engine without a layout pass).
     - `planComposerHeight` — returns the border-box height that fits the content between an inclusive row floor and ceiling, additionally bounded by an optional `availableHeight`.
   - `COMPOSER_COLLAPSED_ROWS` (`2..10`) and `COMPOSER_EXPANDED_ROWS` (`10..24`) are the only place the row bounds live.
   - `COMPOSER_MAX_VIEWPORT_FRACTION` (`0.5`) caps the field at half the window height so the transcript viewport is never pushed off screen on short displays; the ceiling can never drive the field below its row floor.

2. **`useAutoGrowTextarea` hook applies the plan**:
   - `ui/src/hooks/useAutoGrowTextarea.ts` collapses the field to `height: auto`, measures it, and applies the planned px height in a layout effect keyed on the draft value and the expanded flag.
   - Collapsing to `auto` before measuring is what lets a shrunken draft release height; a textarea otherwise reports the `scrollHeight` of the box it already occupies.
   - The hook also re-plans on `window.resize` and on width changes observed by a `ResizeObserver`, because the px bounds resolve from the computed line height and because dragging the sidebar split re-wraps the same draft onto more rows without a window resize.
   - When metrics are unusable the hook leaves `style.height` empty, so the `rows` attribute and the stylesheet keep full control — the field degrades to exactly its previous two-row appearance.

3. **Expand toggle**:
   - `ChatArea` renders a `.composer-expand-btn` next to the send button, toggling a `composerExpanded` state that swaps `COMPOSER_COLLAPSED_ROWS` for `COMPOSER_EXPANDED_ROWS`.
   - The toggle exposes `aria-pressed` and a state-dependent `title`, swaps `Maximize2` / `Minimize2` icons, and follows the composer's own `disabled` state so a closed thread cannot resize a field it cannot edit.
   - The expanded floor is deliberately the collapsed cap (`10` rows), so the toggle visibly enlarges even a one-line draft rather than appearing to do nothing.

4. **Stylesheet changes in `ui/src/App.css`**:
   - The inert `max-height: 120px` is removed from `.composer-textarea`; `overflow-y: auto` is added so the field scrolls its own overflow once the planned height stops growing.
   - Add `.composer-expand-btn` styling consistent with the existing send button (hover, `:focus-visible`, `[aria-pressed="true"]` accent state).

## Consequences

- Long prompts are readable while composing: the field grows line by line to 10 rows, then scrolls, instead of hiding the draft behind a two-line window.
- The expand toggle raises both the floor and the cap (10–24 rows) for unusually long drafts, bounded by half the window height.
- All growth rules are pure functions with direct unit coverage, so row bounds, the scroll clamp, and the viewport ceiling can be changed without touching React or CSS.
- Height stays correct after `window.resize`, after the sidebar split changes the field's width, after the draft is cleared by sending, and while the expanded state is toggled mid-draft.
- Environments without layout metrics (jsdom in tests, non-visual embeds) fall back to the `rows` attribute instead of receiving a guessed inline height.
