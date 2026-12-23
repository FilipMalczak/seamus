import { useCallback, useEffect, useRef, useState } from "react";
import type React from "react";

export interface UseResizablePanelOptions {
  storageKey: string;
  defaultWidth: number;
  minWidth: number;
  maxWidth: number;
  enabled?: boolean;
}

/**
 * Manages click-and-drag horizontal resizing from a right-docked panel's left border,
 * clamping to [minWidth, maxWidth] and persisting the width in localStorage.
 */
export function useResizablePanel({
  storageKey,
  defaultWidth,
  minWidth,
  maxWidth,
  enabled = true,
}: UseResizablePanelOptions) {
  const [width, setWidth] = useState<number>(() => {
    try {
      if (typeof window === "undefined" || !window.localStorage) return defaultWidth;
      const raw = window.localStorage.getItem(storageKey);
      if (!raw) return defaultWidth;
      const parsed = Number(raw);
      if (!Number.isFinite(parsed)) return defaultWidth;
      return Math.max(minWidth, Math.min(maxWidth, parsed));
    } catch {
      return defaultWidth;
    }
  });
  const [isResizing, setIsResizing] = useState(false);
  const dragStartRef = useRef<{ startX: number; startWidth: number } | null>(null);
  const widthRef = useRef(width);
  widthRef.current = width;

  const persistWidth = useCallback(
    (value: number) => {
      try {
        if (typeof window !== "undefined" && window.localStorage) {
          window.localStorage.setItem(storageKey, String(Math.round(value)));
        }
      } catch {
        // Ignore storage errors in restricted environments
      }
    },
    [storageKey]
  );

  const startResize = useCallback(
    (e: React.MouseEvent | React.PointerEvent) => {
      if (!enabled) return;
      e.preventDefault();
      e.stopPropagation();
      dragStartRef.current = { startX: e.clientX, startWidth: widthRef.current };
      setIsResizing(true);
    },
    [enabled]
  );

  const resetWidth = useCallback(() => {
    setWidth(defaultWidth);
    persistWidth(defaultWidth);
  }, [defaultWidth, persistWidth]);

  useEffect(() => {
    if (!isResizing) return;

    const handleMove = (e: MouseEvent) => {
      const start = dragStartRef.current;
      if (!start) return;
      const delta = start.startX - e.clientX;
      const clamped = Math.max(minWidth, Math.min(maxWidth, start.startWidth + delta));
      setWidth(clamped);
    };

    const handleUp = () => {
      setIsResizing(false);
      dragStartRef.current = null;
      persistWidth(widthRef.current);
    };

    window.addEventListener("mousemove", handleMove);
    window.addEventListener("mouseup", handleUp);
    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";

    return () => {
      window.removeEventListener("mousemove", handleMove);
      window.removeEventListener("mouseup", handleUp);
      document.body.style.cursor = "";
      document.body.style.userSelect = "";
    };
  }, [isResizing, minWidth, maxWidth, persistWidth]);

  return { width, isResizing, startResize, resetWidth };
}
