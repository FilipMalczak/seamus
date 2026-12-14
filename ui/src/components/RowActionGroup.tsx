import { useEffect, useRef, useState, type FocusEvent as ReactFocusEvent, type KeyboardEvent as ReactKeyboardEvent, type MouseEvent as ReactMouseEvent, type ReactNode } from "react";
import { Sliders } from "lucide-react";

interface RowActionGroupProps {
  actions: ReactNode;
  pinned?: ReactNode;
  compact?: boolean;
  ariaLabel?: string;
}

/**
 * Collapses a row's secondary action icons behind a single trigger.
 *
 * The action buttons stay mounted so callers and tests can rely on the
 * existing button set; collapsing is purely visual/ARIA state.
 */
export function RowActionGroup({
  actions,
  pinned,
  compact = false,
  ariaLabel = "Row actions",
}: RowActionGroupProps) {
  const [open, setOpen] = useState(false);
  const wrapperRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const closeTimerRef = useRef<number | null>(null);
  const pointerInsideRef = useRef(false);
  const suppressHoverRef = useRef(false);
  const skipNextFocusOpenRef = useRef(false);
  const pointerDownOnTriggerRef = useRef(false);
  const hoverOpenedAtRef = useRef(0);

  const clearCloseTimer = () => {
    if (closeTimerRef.current !== null) {
      window.clearTimeout(closeTimerRef.current);
      closeTimerRef.current = null;
    }
  };

  useEffect(() => {
    return () => {
      if (closeTimerRef.current !== null) {
        window.clearTimeout(closeTimerRef.current);
      }
    };
  }, []);

  const handlePointerEnter = () => {
    pointerInsideRef.current = true;
    clearCloseTimer();
    if (!suppressHoverRef.current) {
      hoverOpenedAtRef.current = Date.now();
      setOpen(true);
    }
  };

  const handlePointerLeave = () => {
    pointerInsideRef.current = false;
    suppressHoverRef.current = false;
    clearCloseTimer();
    closeTimerRef.current = window.setTimeout(() => {
      closeTimerRef.current = null;
      setOpen(false);
    }, 100);
  };

  const handleFocusCapture = (e: ReactFocusEvent<HTMLDivElement>) => {
    const target = e.target as HTMLElement;
    const isTrigger =
      triggerRef.current !== null &&
      (target === triggerRef.current || triggerRef.current.contains(target));

    if (isTrigger && pointerDownOnTriggerRef.current) {
      pointerDownOnTriggerRef.current = false;
      return;
    }
    if (skipNextFocusOpenRef.current) {
      skipNextFocusOpenRef.current = false;
      return;
    }
    if (suppressHoverRef.current && pointerInsideRef.current) {
      return;
    }
    clearCloseTimer();
    setOpen(true);
  };

  const handleBlurCapture = (e: ReactFocusEvent<HTMLDivElement>) => {
    const next = e.relatedTarget as Node | null;
    if (next && wrapperRef.current?.contains(next)) {
      return;
    }
    clearCloseTimer();
    setOpen(false);
  };

  const handleKeyDownCapture = (e: ReactKeyboardEvent<HTMLDivElement>) => {
    if (e.key === "Escape" && open) {
      e.stopPropagation();
      setOpen(false);
      skipNextFocusOpenRef.current = true;
      triggerRef.current?.focus();
    }
  };

  const handleTriggerMouseDown = () => {
    pointerDownOnTriggerRef.current = true;
    window.setTimeout(() => {
      pointerDownOnTriggerRef.current = false;
    }, 0);
  };

  const handleTriggerClick = (e: ReactMouseEvent<HTMLButtonElement>) => {
    e.stopPropagation();
    pointerDownOnTriggerRef.current = false;
    clearCloseTimer();
    if (open) {
      // A touch tap can synthesize a hover-open just before the click; treat
      // that initial click as an open request rather than immediately closing.
      if (Date.now() - hoverOpenedAtRef.current < 300) {
        hoverOpenedAtRef.current = 0;
        suppressHoverRef.current = false;
        return;
      }
      suppressHoverRef.current = pointerInsideRef.current;
      setOpen(false);
    } else {
      suppressHoverRef.current = false;
      hoverOpenedAtRef.current = 0;
      setOpen(true);
    }
  };

  const handleItemsClickCapture = () => {
    // Any gray action collapses the group immediately, even when the action
    // only opens a dialog. Keep it collapsed while the pointer stays inside.
    suppressHoverRef.current = pointerInsideRef.current;
    clearCloseTimer();
    setOpen(false);
  };

  if (actions == null && pinned == null) {
    return null;
  }

  const className = [
    "row-action-group",
    compact ? "row-action-group--compact" : "",
    open ? "is-open" : "",
  ]
    .filter(Boolean)
    .join(" ");

  return (
    <div
      ref={wrapperRef}
      className={className}
      onMouseEnter={handlePointerEnter}
      onMouseLeave={handlePointerLeave}
      onFocusCapture={handleFocusCapture}
      onBlurCapture={handleBlurCapture}
      onKeyDownCapture={handleKeyDownCapture}
    >
      <div
        className="row-action-group-items"
        aria-hidden={!open}
        inert={!open}
        onClickCapture={handleItemsClickCapture}
      >
        {actions}
      </div>
      {pinned && <span className="row-action-group-pinned">{pinned}</span>}
      <button
        ref={triggerRef}
        type="button"
        className="icon-action-btn row-action-group-trigger"
        aria-label={ariaLabel}
        title={ariaLabel}
        aria-expanded={open}
        onMouseDown={handleTriggerMouseDown}
        onClick={handleTriggerClick}
      >
        <Sliders className="size-3.5" />
      </button>
    </div>
  );
}
