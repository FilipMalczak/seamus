import { useState } from "react";
import { Check, MessageSquare, Pencil, Trash2, X } from "lucide-react";


import { formatBubbleTime, formatFullDate } from "../utils/sequence";
import type { CommentInfo } from "../api/types";


export interface CommentBlockProps {
  comment: CommentInfo;
  readOnly?: boolean;
  onEdit?: (commentId: string, text: string) => Promise<void> | void;
  onDelete?: (commentId: string) => Promise<void> | void;
}


export function CommentBlock({ comment, readOnly = false, onEdit, onDelete }: CommentBlockProps) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(comment.text);
  const [busy, setBusy] = useState(false);
  const formattedTime = formatBubbleTime(comment.created_at);
  const fullTimestamp = formatFullDate(comment.created_at);


  const handleSave = async () => {
    const trimmed = draft.trim();
    if (!trimmed || busy) return;
    setBusy(true);
    try {
      await onEdit?.(comment.id, trimmed);
      setEditing(false);
    } finally {
      setBusy(false);
    }
  };


  const handleDelete = async () => {
    if (busy) return;
    setBusy(true);
    try {
      await onDelete?.(comment.id);
    } finally {
      setBusy(false);
    }
  };


  return (
    <div className="comment-row" data-comment-id={comment.id}>
      <div className="comment-avatar">
        <MessageSquare className="size-4 text-amber-400" />
      </div>
      <div className="comment-content-wrapper">
        <div className="comment-header">
          <span className="comment-sender">Comment</span>
          <span className="message-time" title={fullTimestamp}>
            {formattedTime}
          </span>
          {!readOnly && !editing && (
            <span className="comment-actions">
              <button
                type="button"
                className="comment-action-btn"
                title="Edit comment"
                aria-label="Edit comment"
                onClick={() => {
                  setDraft(comment.text);
                  setEditing(true);
                }}
              >
                <Pencil className="size-3.5" />
              </button>
              <button
                type="button"
                className="comment-action-btn"
                title="Delete comment"
                aria-label="Delete comment"
                onClick={handleDelete}
              >
                <Trash2 className="size-3.5" />
              </button>
            </span>
          )}
        </div>
        {editing ? (
          <div className="comment-editor">
            <textarea
              className="comment-textarea"
              value={draft}
              onChange={(event) => setDraft(event.target.value)}
              rows={2}
            />
            <div className="comment-editor-actions">
              <button
                type="button"
                className="comment-save-btn"
                onClick={handleSave}
                disabled={!draft.trim() || busy}
                title="Save comment"
                aria-label="Save comment"
              >
                <Check className="size-3.5" />
              </button>
              <button
                type="button"
                className="comment-cancel-btn"
                onClick={() => setEditing(false)}
                disabled={busy}
                title="Cancel"
                aria-label="Cancel"
              >
                <X className="size-3.5" />
              </button>
            </div>
          </div>
        ) : (
          <div className="comment-card">{comment.text}</div>
        )}
      </div>
    </div>
  );
}
