/**
 * Geometry for the chat composer textarea.
 *
 * The composer must grow with its content up to a readable cap and then
 * scroll, instead of staying a fixed two-row box. All sizing decisions live
 * here so the growth rules are pure and exhaustively testable; the React hook
 * only measures the element and applies the result.
 *
 * The textarea inherits the global `box-sizing: border-box`, so the height
 * computed here is a full border-box height: content plus padding plus border.
 */

/** Row bounds for the normal (collapsed) composer. */
export const COMPOSER_COLLAPSED_ROWS = { min: 2, max: 10 } as const;

/**
 * Row bounds for the explicitly expanded composer: the floor is raised so the
 * expand toggle visibly enlarges the field even when the draft is short.
 */
export const COMPOSER_EXPANDED_ROWS = { min: 10, max: 24 } as const;

/**
 * Upper bound on the composer's share of the window height. The conversation
 * viewport sits in the same column, so an unbounded field would push it out of
 * view on short screens; past this share the textarea scrolls instead.
 */
export const COMPOSER_MAX_VIEWPORT_FRACTION = 0.5;

export type ComposerRowBounds = {
  min: number;
  max: number;
};

/** A raw measurement of a textarea's box and font metrics, in px. */
export type ComposerMetrics = {
  /** Content height reported by `scrollHeight` (padding included, border excluded). */
  scrollHeight: number;
  /** Resolved line height, used to translate row bounds into px. */
  lineHeight: number;
  paddingTop: number;
  paddingBottom: number;
  borderTop: number;
  borderBottom: number;
};

/**
 * Resolve a computed CSS length into pixels.
 *
 * Unitless values are rejected rather than parsed: `getComputedStyle` reports
 * lengths in px once layout has run, so a bare number is either a unitless
 * multiplier (`line-height: 1.4`) or a non-length keyword and must not be read
 * as px.
 *
 * @param value Computed style value, e.g. `"12px"`.
 * @returns The numeric pixel value, or `null` when it is not an absolute length.
 */
export function parseCssPixels(value: string | null | undefined): number | null {
  if (!value) return null;
  const match = /^(-?\d*\.?\d+)px$/.exec(value.trim());
  if (!match) return null;
  const parsed = Number.parseFloat(match[1]);
  return Number.isFinite(parsed) ? parsed : null;
}

/**
 * Measure the metrics that the height plan needs from a live textarea.
 *
 * @param element The composer textarea.
 * @returns The metrics, or `null` when the element cannot be measured (detached,
 *   hidden, or running without a layout engine).
 */
export function measureComposerMetrics(
  element: HTMLTextAreaElement
): ComposerMetrics | null {
  if (typeof window === "undefined" || typeof window.getComputedStyle !== "function") {
    return null;
  }
  const style = window.getComputedStyle(element);
  const fontSize = parseCssPixels(style.fontSize);
  // `line-height: normal` has no absolute resolution, so fall back to the
  // stylesheet's 1.4 multiplier over the font size.
  const lineHeight =
    parseCssPixels(style.lineHeight) ?? (fontSize !== null ? fontSize * 1.4 : null);
  if (lineHeight === null || lineHeight <= 0) return null;
  if (!Number.isFinite(element.scrollHeight) || element.scrollHeight <= 0) return null;

  return {
    scrollHeight: element.scrollHeight,
    lineHeight,
    paddingTop: parseCssPixels(style.paddingTop) ?? 0,
    paddingBottom: parseCssPixels(style.paddingBottom) ?? 0,
    borderTop: parseCssPixels(style.borderTopWidth) ?? 0,
    borderBottom: parseCssPixels(style.borderBottomWidth) ?? 0,
  };
}

/**
 * Choose the border-box height that fits the content within `bounds`.
 *
 * The row minimum and the content height both raise the field; the row maximum
 * and `availableHeight` (when given) both lower it. Returning a height below
 * the content height is deliberate: the textarea then scrolls its own overflow
 * rather than growing further.
 *
 * @param metrics The measured metrics.
 * @param bounds Inclusive row bounds.
 * @param options.availableHeight Hard ceiling in px for the whole field, e.g. a
 *   share of the window height.
 * @returns The border-box height in px, or `null` when the metrics are unusable
 *   and the stylesheet should keep full control of the size.
 */
export function planComposerHeight(
  metrics: ComposerMetrics,
  bounds: ComposerRowBounds,
  options: { availableHeight?: number | null } = {}
): number | null {
  const {
    lineHeight,
    scrollHeight,
    paddingTop,
    paddingBottom,
    borderTop,
    borderBottom,
  } = metrics;
  if (!Number.isFinite(lineHeight) || lineHeight <= 0) return null;
  if (!Number.isFinite(scrollHeight) || scrollHeight <= 0) return null;
  if (!Number.isFinite(bounds.min) || !Number.isFinite(bounds.max)) return null;
  if (bounds.max < bounds.min) return null;

  const verticalExtras = paddingTop + paddingBottom + borderTop + borderBottom;
  const contentHeight = Math.max(0, scrollHeight - paddingTop - paddingBottom);
  const minHeight = bounds.min * lineHeight + verticalExtras;
  let maxHeight = bounds.max * lineHeight + verticalExtras;

  const { availableHeight } = options;
  if (typeof availableHeight === "number" && Number.isFinite(availableHeight)) {
    // Never honour a ceiling that would push the field below its row minimum;
    // a pathological window size must not collapse the composer to nothing.
    maxHeight = Math.max(Math.min(maxHeight, availableHeight), minHeight);
  }

  return Math.min(Math.max(contentHeight + verticalExtras, minHeight), maxHeight);
}
