import { useCallback, useEffect, useState } from "react";
import { Archive, Check, Copy, Download, X } from "lucide-react";

import {
  downloadSessionArchive,
  getArchivedTranscript,
  getSessionTranscript,
  type TranscriptExportOptions,
} from "../api/client";
import { copyText } from "../utils/clipboard";

export type TranscriptPreset = "pr" | "showcase" | "audit" | "minimal";

interface TranscriptFlag {
  key: string;
  label: string;
  defaultValue: boolean;
}

// Mirrors `TranscriptOptions` on the backend. `max_message_chars` is edited
// separately because it is numeric rather than a checkbox.
const FLAGS: TranscriptFlag[] = [
  { key: "include_header", label: "Session header", defaultValue: true },
  { key: "include_synthetic", label: "Synthetic events", defaultValue: true },
  { key: "include_supervisory", label: "Supervisory messages", defaultValue: true },
  { key: "include_artifacts", label: "Artifact references", defaultValue: true },
  { key: "include_hidden_summaries", label: "Hidden-gap summaries", defaultValue: true },
  { key: "include_rewound", label: "Expand rewound regions", defaultValue: true },
  { key: "include_errors", label: "Run errors", defaultValue: true },
  { key: "include_inference_stopped", label: "Inference-stopped markers", defaultValue: true },
  { key: "include_daemons", label: "Daemon answers", defaultValue: true },
  { key: "include_comments", label: "User comments", defaultValue: true },
  { key: "include_reasoning", label: "Reasoning", defaultValue: false },
  { key: "include_tool_calls", label: "Tool call names", defaultValue: false },
  { key: "include_health", label: "Health events", defaultValue: false },
  { key: "include_timestamps", label: "Timestamps", defaultValue: false },
];

// Defaults mirror `PRESETS` on the backend so a preset switch also resets the
// length cap and the toggles to what that preset actually renders. Each entry
// carries a *complete* flag map: switching from a preset that enabled a flag to
// one that disables it must turn it off rather than inherit it.
const SHOWCASE_FLAGS: Record<string, boolean> = Object.fromEntries(
  FLAGS.map((flag) => [flag.key, flag.defaultValue])
);

function presetFlags(overrides: Record<string, boolean>): Record<string, boolean> {
  return { ...SHOWCASE_FLAGS, ...overrides };
}

const PRESETS: {
  id: TranscriptPreset;
  label: string;
  chars: number;
  flags: Record<string, boolean>;
}[] = [
  {
    id: "pr",
    label: "PR",
    chars: 1000,
    flags: presetFlags({
      include_header: false,
      include_artifacts: false,
      include_hidden_summaries: false,
      include_rewound: false,
      include_daemons: false,
    }),
  },
  { id: "showcase", label: "Showcase", chars: 1000, flags: presetFlags({}) },
  {
    id: "audit",
    label: "Full audit",
    chars: 0,
    flags: presetFlags({
      include_reasoning: true,
      include_tool_calls: true,
      include_health: true,
      include_timestamps: true,
    }),
  },
  {
    id: "minimal",
    label: "Minimal",
    chars: 0,
    flags: presetFlags({
      include_header: false,
      include_artifacts: false,
      include_hidden_summaries: false,
      include_rewound: false,
      include_daemons: false,
      include_comments: false,
    }),
  },
];

const PRESET_STORAGE_KEY = "seamus.transcript.preset";
const OPTIONS_STORAGE_KEY = "seamus.transcript.options";

type FlagMap = Record<string, boolean>;

export interface TranscriptOptionsState {
  preset: TranscriptPreset;
  flags: FlagMap;
  maxChars: number;
}

export function defaultOptions(): TranscriptOptionsState {
  const entry = PRESETS[0];
  return { preset: entry.id, flags: { ...entry.flags }, maxChars: entry.chars };
}

function readStoredOptions(): TranscriptOptionsState {
  const base = defaultOptions();
  try {
    const rawPreset = window.localStorage.getItem(PRESET_STORAGE_KEY);
    if (PRESETS.some((candidate) => candidate.id === rawPreset)) {
      base.preset = rawPreset as TranscriptPreset;
    }
    const rawOptions = window.localStorage.getItem(OPTIONS_STORAGE_KEY);
    if (rawOptions) {
      const parsed = JSON.parse(rawOptions) as Partial<TranscriptOptionsState>;
      if (parsed.flags) {
        for (const flag of FLAGS) {
          if (typeof parsed.flags[flag.key] === "boolean") {
            base.flags[flag.key] = parsed.flags[flag.key];
          }
        }
      }
      if (typeof parsed.maxChars === "number" && parsed.maxChars >= 0) {
        base.maxChars = parsed.maxChars;
      }
    }
  } catch {
    // Blocked or corrupted storage: fall back to defaults.
  }
  return base;
}

function persistOptions(state: TranscriptOptionsState): void {
  try {
    window.localStorage.setItem(PRESET_STORAGE_KEY, state.preset);
    window.localStorage.setItem(OPTIONS_STORAGE_KEY, JSON.stringify(state));
  } catch {
    // Storage is a convenience, never a requirement.
  }
}

function buildRequest(state: TranscriptOptionsState): TranscriptExportOptions {
  const payload: TranscriptExportOptions = {
    preset: state.preset,
    max_message_chars: state.maxChars,
  };
  for (const flag of FLAGS) {
    const target = payload as Record<string, string | number | boolean | undefined>;
    target[flag.key] = Boolean(state.flags[flag.key]);
  }
  return payload;
}

function downloadTranscript(filename: string, text: string): void {
  const blob = new Blob([text], { type: "text/markdown" });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  document.body.removeChild(anchor);
  URL.revokeObjectURL(url);
}

export interface TranscriptExportModalProps {
  agentId: string;
  sessionId: string;
  sessionName: string | null;
  /** Archived sessions read their transcript from the read-only /archive surface. */
  source?: "live" | "archive";
  onClose: () => void;
}

export function TranscriptExportModal({
  agentId,
  sessionId,
  sessionName,
  source = "live",
  onClose,
}: TranscriptExportModalProps) {
  const [options, setOptions] = useState<TranscriptOptionsState>(readStoredOptions);
  const [transcript, setTranscript] = useState<string>("");
  const [generating, setGenerating] = useState<boolean>(false);
  const [downloadingArchive, setDownloadingArchive] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState<boolean>(false);
  const [showOptions, setShowOptions] = useState<boolean>(false);

  useEffect(() => {
    persistOptions(options);
  }, [options]);

  useEffect(() => {
    if (!copied) return;
    const timer = window.setTimeout(() => setCopied(false), 2000);
    return () => window.clearTimeout(timer);
  }, [copied]);

  const handlePreset = (preset: TranscriptPreset) => {
    const entry = PRESETS.find((candidate) => candidate.id === preset);
    setOptions((prev) => ({
      ...prev,
      preset,
      maxChars: entry?.chars ?? 0,
      flags: { ...(entry?.flags ?? SHOWCASE_FLAGS) },
    }));
  };

  const handleToggle = (key: string) => {
    setOptions((prev) => ({
      ...prev,
      flags: { ...prev.flags, [key]: !prev.flags[key] },
    }));
  };

  const handleGenerate = useCallback(async () => {
    setGenerating(true);
    setError(null);
    try {
      const text =
        source === "archive"
          ? await getArchivedTranscript(agentId, sessionId, buildRequest(options))
          : await getSessionTranscript(agentId, sessionId, buildRequest(options));
      setTranscript(text);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setGenerating(false);
    }
  }, [agentId, sessionId, options]);

  const handleCopy = async () => {
    if (!transcript) return;
    const ok = await copyText(transcript);
    setCopied(ok);
    if (!ok) setError("Copying to the clipboard was blocked by the browser.");
  };

  const handleDownload = () => {
    if (!transcript) return;
    const name = `${sessionName || sessionId}-transcript.md`;
    downloadTranscript(name, transcript);
  };

  const handleDownloadArchive = useCallback(async () => {
    setDownloadingArchive(true);
    setError(null);
    try {
      const { blob, filename } = await downloadSessionArchive(agentId, sessionId, {
        archived: source === "archive",
      });
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = filename;
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setDownloadingArchive(false);
    }
  }, [agentId, sessionId, source]);

  return (
    <div className="modal-backdrop" onClick={onClose} role="dialog" aria-modal="true">
      <div
        className="modal-panel transcript-modal"
        data-testid="transcript-modal"
        onClick={(event) => event.stopPropagation()}
      >
        <div className="modal-header">
          <div className="modal-title">
            <h3>Export Session</h3>
          </div>
          <button type="button" className="icon-btn" onClick={onClose} aria-label="Close modal">
            <X size={18} />
          </button>
        </div>

        <div className="modal-body transcript-modal-body">
          <div className="session-archive-export-box" style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: "12px", padding: "10px 12px", borderRadius: "8px", border: "1px solid var(--border-subtle, #27272a)", background: "var(--surface-elevated, rgba(255,255,255,0.03))", marginBottom: "12px" }}>
            <div style={{ fontSize: "0.82rem", color: "var(--text-secondary, #a1a1aa)" }}>
              <div style={{ fontWeight: 600, color: "var(--text-primary, #f4f4f5)", marginBottom: "2px" }}>
                Full Session Archive (.seamus.tar.gz)
              </div>
              <div>
                Events, daemon calls, config, credentials, checkpoints &amp; workspace Git history.
              </div>
            </div>
            <button
              type="button"
              className="btn-primary"
              data-testid="session-archive-download"
              disabled={downloadingArchive}
              onClick={() => void handleDownloadArchive()}
              style={{ display: "inline-flex", alignItems: "center", gap: "6px", whiteSpace: "nowrap" }}
            >
              <Archive size={14} />
              <span>{downloadingArchive ? "Exporting..." : "Download Archive"}</span>
            </button>
          </div>

          <div className="transcript-preset-row">
            {PRESETS.map((preset) => (
              <button
                key={preset.id}
                type="button"
                className={`btn-secondary transcript-preset${
                  options.preset === preset.id ? " active" : ""
                }`}
                data-testid={`transcript-preset-${preset.id}`}
                onClick={() => handlePreset(preset.id)}
              >
                {preset.label}
              </button>
            ))}
            <button
              type="button"
              className="btn-secondary btn-sm"
              onClick={() => setShowOptions((prev) => !prev)}
            >
              {showOptions ? "Hide options" : "Options"}
            </button>
          </div>

          {showOptions && (
            <div className="transcript-options">
              {FLAGS.map((flag) => (
                <label key={flag.key} className="transcript-option-row">
                  <input
                    type="checkbox"
                    checked={Boolean(options.flags[flag.key])}
                    onChange={() => handleToggle(flag.key)}
                  />
                  {flag.label}
                </label>
              ))}
              <label className="transcript-option-row">
                Max chars / message
                <input
                  type="number"
                  min={0}
                  className="transcript-max-chars"
                  value={options.maxChars}
                  onChange={(event) =>
                    setOptions((prev) => ({
                      ...prev,
                      maxChars: Math.max(0, Number(event.target.value) || 0),
                    }))
                  }
                />
                <span className="transcript-hint">0 = unlimited</span>
              </label>
            </div>
          )}

          <div className="transcript-actions">
            <button
              type="button"
              className="btn-secondary"
              data-testid="transcript-generate"
              onClick={() => void handleGenerate()}
              disabled={generating}
            >
              {generating ? "Generating…" : "Generate"}
            </button>
            <button
              type="button"
              className="btn-secondary"
              data-testid="transcript-copy"
              onClick={() => void handleCopy()}
              disabled={!transcript}
            >
              {copied ? <Check className="size-3" /> : <Copy className="size-3" />}
              <span>{copied ? "Copied" : "Copy"}</span>
            </button>
            <button
              type="button"
              className="btn-secondary"
              data-testid="transcript-download"
              onClick={handleDownload}
              disabled={!transcript}
            >
              <Download className="size-3" />
              <span>Download .md</span>
            </button>
          </div>

          {error && (
            <div className="transcript-error" data-testid="transcript-error">
              {error}
            </div>
          )}

          <textarea
            className="transcript-output"
            data-testid="transcript-output"
            readOnly
            value={transcript}
            disabled={generating}
            placeholder="Choose a preset and click Generate to build the transcript."
          />
        </div>
      </div>
    </div>
  );
}
