import { useCallback, useEffect, useLayoutEffect, useRef, type RefObject } from "react";

import {
  COMPOSER_COLLAPSED_ROWS,
  COMPOSER_EXPANDED_ROWS,
  COMPOSER_MAX_VIEWPORT_FRACTION,
  measureComposerMetrics,
  planComposerHeight,
} from "../utils/composer";

export interface UseAutoGrowTextareaOptions {
  /** The draft being edited; every change re-plans the height. */
  value: string;
  /** Whether the composer is in its explicit expanded mode. */
  expanded: boolean;
}

export interface AutoGrowTextareaHandle {
  /** Attach to the textarea under control. */
  textareaRef: RefObject<HTMLTextAreaElement | null>;
}

/**
 * Keeps the composer textarea sized to its content.
 *
 * Height is recomputed from `value` on every keystroke and whenever the
 * expanded mode changes. Past the row cap the height stops growing, so the
 * textarea's own overflow scrolling takes over instead of pushing the
 * conversation viewport off screen.
 *
 * The plan is also re-run on window resizes and on width changes of the field
 * itself, because the row bounds resolve to px from the computed line height
 * and because a narrower field wraps the same draft onto more rows.
 */
export function useAutoGrowTextarea({
  value,
  expanded,
}: UseAutoGrowTextareaOptions): AutoGrowTextareaHandle {
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const lastWidthRef = useRef<number | null>(null);
  const bounds = expanded ? COMPOSER_EXPANDED_ROWS : COMPOSER_COLLAPSED_ROWS;
  const minRows = bounds.min;
  const maxRows = bounds.max;

  const resize = useCallback(() => {
    const element = textareaRef.current;
    if (!element) return;

    // Collapse to `auto` first: `scrollHeight` reports the height of the
    // current box, so a shrunken draft would otherwise never release height.
    element.style.height = "auto";
    const metrics = measureComposerMetrics(element);
    const height = metrics
      ? planComposerHeight(metrics, { min: minRows, max: maxRows }, {
          availableHeight:
            typeof window === "undefined"
              ? null
              : window.innerHeight * COMPOSER_MAX_VIEWPORT_FRACTION,
        })
      : null;
    // Without usable metrics (no layout engine) the `rows` attribute and the
    // stylesheet own the size; an inline height would only make it worse.
    element.style.height = height === null ? "" : `${height}px`;
  }, [minRows, maxRows]);

  useLayoutEffect(() => {
    resize();
  }, [resize, value, expanded]);

  useEffect(() => {
    if (typeof window === "undefined") return;
    window.addEventListener("resize", resize);
    return () => window.removeEventListener("resize", resize);
  }, [resize]);

  // The sidebar split is draggable, so the field can change width without a
  // window resize; re-wrap and re-plan whenever that happens. The first
  // observed width is recorded without resizing, since the layout effect has
  // already planned that geometry.
  useEffect(() => {
    const element = textareaRef.current;
    if (!element || typeof ResizeObserver === "undefined") return;
    lastWidthRef.current = element.clientWidth;
    const observer = new ResizeObserver(() => {
      const width = element.clientWidth;
      if (width === lastWidthRef.current) return;
      lastWidthRef.current = width;
      resize();
    });
    observer.observe(element);
    return () => observer.disconnect();
  }, [resize]);

  return { textareaRef };
}
