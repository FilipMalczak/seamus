import { useEffect, useState } from "react";
import type { MouseEvent } from "react";
import { Check, Copy, GitBranch } from "lucide-react";
import { copyText } from "../utils/clipboard";

interface CopyBranchButtonProps {
  branch: string;
  className?: string;
}

type CopyStatus = "idle" | "copied" | "failed";

/**
 * Copy quick action for a branch-name token.
 *
 * Clicks are cancelled and stopped so the button can sit inside a `<label>` or
 * a clickable row without activating the surrounding control.
 */
export function CopyBranchButton({ branch, className }: CopyBranchButtonProps) {
  const [status, setStatus] = useState<CopyStatus>("idle");

  useEffect(() => {
    if (status === "idle") return;
    const timer = setTimeout(() => setStatus("idle"), 2000);
    return () => clearTimeout(timer);
  }, [status]);

  const handleCopy = async (e: MouseEvent<HTMLButtonElement>) => {
    e.preventDefault();
    e.stopPropagation();
    const ok = await copyText(branch);
    setStatus(ok ? "copied" : "failed");
  };

  const label =
    status === "copied"
      ? "Copied!"
      : status === "failed"
        ? "Copy failed"
        : `Copy branch name: ${branch}`;

  return (
    <button
      type="button"
      className={`git-branch-copy-btn${status === "idle" ? "" : ` ${status}`}${
        className ? ` ${className}` : ""
      }`}
      onClick={(e) => void handleCopy(e)}
      title={label}
      aria-label={label}
    >
      {status === "copied" ? (
        <Check className="git-icon-xs" />
      ) : (
        <Copy className="git-icon-xs" />
      )}
    </button>
  );
}

interface BranchNameProps {
  name: string;
  /** Renders the pill variant when set. */
  tone?: "initial" | "current";
  /** Pill micro-label, e.g. `initial`. */
  label?: string;
  /** Tooltip on the branch-name token (or on the pill wrapper). */
  title?: string;
  /** Explicit accessible name for the pill. */
  ariaLabel?: string;
  className?: string;
  iconClassName?: string;
  showIcon?: boolean;
  showCopy?: boolean;
}

/**
 * Renders a branch name as an icon + monospace token with a copy action, or as
 * a tinted pill when `tone` is set. See `knowledge/design.md` (`UI-001`).
 */
export function BranchName({
  name,
  tone,
  label,
  title,
  ariaLabel,
  className,
  iconClassName = "git-icon-xs git-branch-icon",
  showIcon = true,
  showCopy = true,
}: BranchNameProps) {
  if (tone) {
    return (
      <span
        className={`git-branch-pill git-branch-pill-${tone}${className ? ` ${className}` : ""}`}
        title={title}
        aria-label={ariaLabel}
      >
        {showIcon && <GitBranch className="git-icon-xs" />}
        <span className="git-branch-pill-label">{label}</span>
        <span className="git-branch-pill-value">{name}</span>
        {showCopy && <CopyBranchButton branch={name} />}
      </span>
    );
  }

  return (
    <span className={`git-branch-token${className ? ` ${className}` : ""}`}>
      {showIcon && <GitBranch className={iconClassName} />}
      <span className="git-branch-name" title={title}>
        {name}
      </span>
      {showCopy && <CopyBranchButton branch={name} />}
    </span>
  );
}
