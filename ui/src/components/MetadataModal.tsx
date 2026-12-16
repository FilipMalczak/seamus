import { useEffect, useMemo, useState } from "react";
import { Plus, Save, Tag, Trash2, X } from "lucide-react";


import type { EntityMetadata, JsonPrimitive } from "../api/types";


export type MetadataScope = "agent" | "session" | "thread";


interface PropertyRow {
  id: number;
  key: string;
  kind: "string" | "number" | "boolean" | "null";
  value: string;
}


const SLUG_PATTERN = /^[a-z0-9]+(?:-[a-z0-9]+)*$/;


const PROPERTY_KINDS: { id: PropertyRow["kind"]; label: string }[] = [
  { id: "string", label: "text" },
  { id: "number", label: "number" },
  { id: "boolean", label: "boolean" },
  { id: "null", label: "null" },
];


function nextRowId(rows: PropertyRow[]): number {
  return rows.reduce((max, row) => Math.max(max, row.id), 0) + 1;
}


function inferKind(value: JsonPrimitive): PropertyRow["kind"] {
  if (value === null) return "null";
  if (typeof value === "boolean") return "boolean";
  if (typeof value === "number") return "number";
  return "string";
}


function rowsFromMetadata(metadata?: EntityMetadata | null): PropertyRow[] {
  const base: PropertyRow[] = [];
  let id = 1;
  for (const [key, value] of Object.entries(metadata?.properties ?? {})) {
    base.push({ id: id++, key, kind: inferKind(value), value: value === null ? "" : String(value) });
  }
  return base;
}


function coerceValue(row: PropertyRow): JsonPrimitive | undefined {
  if (row.kind === "null") return null;
  if (row.kind === "boolean") {
    if (row.value === "true") return true;
    if (row.value === "false") return false;
    return undefined;
  }
  if (row.kind === "number") {
    if (row.value.trim() === "") return undefined;
    const parsed = Number(row.value);
    return Number.isFinite(parsed) ? parsed : undefined;
  }
  return row.value;
}


export interface MetadataModalProps {
  isOpen: boolean;
  title: string;
  scope: MetadataScope;
  metadata?: EntityMetadata | null;
  readOnly?: boolean;
  onClose: () => void;
  onSave: (payload: { notes: string; labels: string[]; properties: Record<string, JsonPrimitive> }) => Promise<void>;
}


export function MetadataModal({
  isOpen,
  title,
  scope,
  metadata,
  readOnly = false,
  onClose,
  onSave,
}: MetadataModalProps) {
  const [notes, setNotes] = useState("");
  const [labels, setLabels] = useState<string[]>([]);
  const [labelDraft, setLabelDraft] = useState("");
  const [rows, setRows] = useState<PropertyRow[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);


  useEffect(() => {
    if (!isOpen) return;
    setNotes(metadata?.notes ?? "");
    setLabels(metadata?.labels ?? []);
    setLabelDraft("");
    setRows(rowsFromMetadata(metadata));
    setError(null);
    setBusy(false);
  }, [isOpen, metadata]);


  const labelError = useMemo(() => {
    if (!labelDraft.trim()) return null;
    return SLUG_PATTERN.test(labelDraft.trim())
      ? null
      : "Labels must be lowercase slugs (e.g. infra, needs-review).";
  }, [labelDraft]);


  if (!isOpen) return null;


  const addLabel = () => {
    const slug = labelDraft.trim();
    if (!slug || !SLUG_PATTERN.test(slug) || labels.includes(slug)) return;
    setLabels([...labels, slug]);
    setLabelDraft("");
  };


  const addRow = () => {
    setRows([...rows, { id: nextRowId(rows), key: "", kind: "string", value: "" }]);
  };


  const updateRow = (id: number, patch: Partial<PropertyRow>) => {
    setRows(rows.map((row) => (row.id === id ? { ...row, ...patch } : row)));
  };


  const removeRow = (id: number) => {
    setRows(rows.filter((row) => row.id !== id));
  };


  const handleSave = async () => {
    const finalLabels = [...labels];
    const pendingSlug = labelDraft.trim();
    if (pendingSlug && SLUG_PATTERN.test(pendingSlug) && !finalLabels.includes(pendingSlug)) {
      finalLabels.push(pendingSlug);
    }
    const properties: Record<string, JsonPrimitive> = {};
    for (const row of rows) {
      const key = row.key.trim();
      if (!key) continue;
      const coerced = coerceValue(row);
      if (coerced === undefined) {
        setError(`Property '${key}' needs a valid ${row.kind} value.`);
        return;
      }
      properties[key] = coerced;
    }
    setBusy(true);
    setError(null);
    try {
      await onSave({ notes, labels: finalLabels, properties });
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };


  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div
        className="modal-panel metadata-modal"
        onClick={(event) => event.stopPropagation()}
        role="dialog"
        aria-label={`${title} metadata`}
      >
        <div className="modal-header">
          <div className="modal-title">
            <Tag className="size-4 text-amber-400" />
            <h3>{title}</h3>
          </div>
          <button type="button" className="icon-btn" onClick={onClose} title="Close">
            <X className="size-4" />
          </button>
        </div>


        <div className="modal-body">
          <p className="modal-description">
            {scope === "thread" ? "Thread" : scope === "session" ? "Session" : "Agent"} metadata is
            visible only to you. It is never sent to the model, checkpoints, or prompts.
          </p>


          <label className="metadata-field">
            <span className="metadata-field-label">Notes</span>
            <textarea
              className="metadata-notes"
              value={notes}
              rows={4}
              readOnly={readOnly}
              placeholder="Free-form notes about this entity"
              onChange={(event) => setNotes(event.target.value)}
            />
          </label>


          <div className="metadata-field">
            <span className="metadata-field-label">Labels</span>
            <div className="metadata-labels">
              {labels.map((label) => (
                <span key={label} className="metadata-label-pill">
                  {label}
                  {!readOnly && (
                    <button
                      type="button"
                      className="metadata-label-remove"
                      onClick={() => setLabels(labels.filter((item) => item !== label))}
                      aria-label={`Remove label ${label}`}
                      title={`Remove ${label}`}
                    >
                      <X className="size-3" />
                    </button>
                  )}
                </span>
              ))}
              {labels.length === 0 && <span className="metadata-empty">No labels</span>}
            </div>
            {!readOnly && (
              <>
                <div className="metadata-label-input-row">
                  <input
                    type="text"
                    className="metadata-label-input"
                    value={labelDraft}
                    placeholder="add-label"
                    onChange={(event) => setLabelDraft(event.target.value)}
                    onKeyDown={(event) => {
                      if (event.key === "Enter") {
                        event.preventDefault();
                        addLabel();
                      }
                    }}
                  />
                  <button
                    type="button"
                    className="metadata-add-btn"
                    onClick={addLabel}
                    disabled={!labelDraft.trim() || Boolean(labelError)}
                  >
                    <Plus className="size-3.5" />
                  </button>
                </div>
                {labelError && <span className="metadata-hint-error">{labelError}</span>}
              </>
            )}
          </div>


          <div className="metadata-field">
            <span className="metadata-field-label">Properties</span>
            <div className="metadata-property-rows">
              {rows.map((row) => (
                <div className="metadata-property-row" key={row.id}>
                  <input
                    type="text"
                    className="metadata-property-key"
                    value={row.key}
                    readOnly={readOnly}
                    placeholder="key"
                    onChange={(event) => updateRow(row.id, { key: event.target.value })}
                  />
                  <select
                    className="metadata-property-kind"
                    value={row.kind}
                    disabled={readOnly}
                    onChange={(event) => {
                      const nextKind = event.target.value as PropertyRow["kind"];
                      updateRow(row.id, {
                        kind: nextKind,
                        ...(nextKind === "boolean" && row.value !== "true" && row.value !== "false"
                          ? { value: "true" }
                          : {}),
                        ...(nextKind === "null" ? { value: "" } : {}),
                      });
                    }}
                  >
                    {PROPERTY_KINDS.map((kind) => (
                      <option key={kind.id} value={kind.id}>
                        {kind.label}
                      </option>
                    ))}
                  </select>
                  {row.kind === "boolean" ? (
                    <select
                      className="metadata-property-value"
                      value={row.value === "false" ? "false" : "true"}
                      disabled={readOnly}
                      onChange={(event) => updateRow(row.id, { value: event.target.value })}
                    >
                      <option value="true">true</option>
                      <option value="false">false</option>
                    </select>
                  ) : (
                    <input
                      type="text"
                      className="metadata-property-value"
                      value={row.value}
                      readOnly={readOnly || row.kind === "null"}
                      disabled={row.kind === "null"}
                      placeholder={row.kind === "null" ? "null" : "value"}
                      onChange={(event) => updateRow(row.id, { value: event.target.value })}
                    />
                  )}
                  {!readOnly && (
                    <button
                      type="button"
                      className="metadata-row-remove"
                      onClick={() => removeRow(row.id)}
                      aria-label="Remove property"
                      title="Remove property"
                    >
                      <Trash2 className="size-3.5" />
                    </button>
                  )}
                </div>
              ))}
              {rows.length === 0 && <span className="metadata-empty">No properties</span>}
            </div>
            {!readOnly && (
              <button type="button" className="metadata-add-row-btn" onClick={addRow}>
                <Plus className="size-3.5" /> Add property
              </button>
            )}
          </div>


          {error && <div className="alert-error">{error}</div>}
        </div>


        <div className="modal-footer">
          <span className="metadata-timestamp">
            {metadata?.updated_at ? `Updated ${new Date(metadata.updated_at).toLocaleString()}` : ""}
          </span>
          <div className="footer-actions">
            <button type="button" className="btn-secondary" onClick={onClose}>
              {readOnly ? "Close" : "Cancel"}
            </button>
            {!readOnly && (
              <button
                type="button"
                className="btn-primary"
                onClick={handleSave}
                disabled={busy}
              >
                <Save className="size-3.5" /> Save
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
