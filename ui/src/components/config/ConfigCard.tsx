import type { ReactNode } from "react";
import { ChevronDown, ChevronRight, Lock } from "lucide-react";

interface ConfigCardProps {
  id: string;
  title: string;
  summary?: string;
  readOnly?: boolean;
  isExpanded: boolean;
  onToggle: () => void;
  cardRef?: (el: HTMLElement | null) => void;
  children: ReactNode;
}

export function ConfigCard({
  id,
  title,
  summary,
  readOnly = false,
  isExpanded,
  onToggle,
  cardRef,
  children,
}: ConfigCardProps) {
  return (
    <section
      id={`config-card-${id}`}
      ref={cardRef}
      className={`config-card ${isExpanded ? "expanded" : "collapsed"} ${
        readOnly ? "readonly" : ""
      }`}
    >
      <button
        type="button"
        className="config-card-header"
        onClick={onToggle}
        aria-expanded={isExpanded}
      >
        <span className="config-card-chevron">
          {isExpanded ? <ChevronDown className="size-4" /> : <ChevronRight className="size-4" />}
        </span>
        <span className="config-card-title">{title}</span>
        {readOnly && (
          <span className="config-card-readonly-badge">
            <Lock className="size-3" />
            <span>Read-only</span>
          </span>
        )}
        {summary && <span className="config-card-summary">{summary}</span>}
      </button>

      {isExpanded && <div className="config-card-body">{children}</div>}
    </section>
  );
}

