import { useState } from "react";
import { Loader2, Upload, X } from "lucide-react";
import { listMountedRepoBranches, pushMountedRepoUpstream } from "../api/client";

interface PushToGitPopoverProps {
  agentId: string;
  sessionId: string;
  repoId: string;
  defaultBranch: string;
  onPushed?: () => void;
}

export function PushToGitPopover({
  agentId,
  sessionId,
  repoId,
  defaultBranch,
  onPushed,
}: PushToGitPopoverProps) {
  const [isOpen, setIsOpen] = useState<boolean>(false);
  const [loadingBranches, setLoadingBranches] = useState<boolean>(false);
  const [branches, setBranches] = useState<string[]>([]);
  const [selectedBranches, setSelectedBranches] = useState<string[]>([defaultBranch]);
  const [pushAll, setPushAll] = useState<boolean>(false);
  const [pushTags, setPushTags] = useState<boolean>(false);
  const [pushing, setPushing] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const [resultMsg, setResultMsg] = useState<string | null>(null);

  const openPicker = async () => {
    setIsOpen(true);
    setError(null);
    setResultMsg(null);
    setLoadingBranches(true);
    try {
      const res = await listMountedRepoBranches(agentId, sessionId, repoId);
      const fetched = res.branches || [];
      setBranches(fetched);
      if (fetched.includes(defaultBranch)) {
        setSelectedBranches([defaultBranch]);
      } else if (fetched.length > 0) {
        setSelectedBranches([fetched[0]]);
      } else {
        setSelectedBranches([]);
      }
    } catch (err: any) {
      setError(err?.message || "Failed to load local branches.");
    } finally {
      setLoadingBranches(false);
    }
  };

  const toggleBranch = (b: string) => {
    setSelectedBranches((prev) =>
      prev.includes(b) ? prev.filter((item) => item !== b) : [...prev, b]
    );
  };

  const handlePush = async () => {
    setError(null);
    setResultMsg(null);
    setPushing(true);
    try {
      const res = await pushMountedRepoUpstream(agentId, sessionId, repoId, {
        branches: pushAll ? [] : selectedBranches,
        all: pushAll,
        tags: pushTags,
      });
      setResultMsg(res.output || "Pushed successfully.");
      onPushed?.();
    } catch (err: any) {
      setError(err?.message || "Push failed.");
    } finally {
      setPushing(false);
    }
  };

  return (
    <div className="relative inline-block">
      <button
        type="button"
        className="changes-gitea-link-pill"
        onClick={() => (isOpen ? setIsOpen(false) : void openPicker())}
        title="Push local branches to external upstream repository"
      >
        <Upload className="size-3" />
        <span>Push to Git</span>
      </button>

      {isOpen && (
        <div className="mt-2 p-3 rounded border border-zinc-700 bg-zinc-900 shadow-lg space-y-2.5 min-w-[260px]">
          <div className="flex items-center justify-between">
            <span className="text-xs font-semibold text-zinc-100">Push to Upstream</span>
            <button
              type="button"
              className="icon-btn text-zinc-400 hover:text-zinc-200"
              onClick={() => setIsOpen(false)}
            >
              <X className="size-3.5" />
            </button>
          </div>

          {loadingBranches ? (
            <div className="text-xs text-zinc-400 flex items-center gap-1.5">
              <Loader2 className="size-3.5 animate-spin" /> Loading branches...
            </div>
          ) : (
            <>
              <div className="space-y-1 max-h-36 overflow-y-auto">
                {branches.length === 0 ? (
                  <div className="text-xs text-zinc-500">No local branches found.</div>
                ) : (
                  branches.map((b) => (
                    <label
                      key={b}
                      className={`flex items-center gap-2 text-xs ${
                        pushAll ? "text-zinc-500" : "text-zinc-200 cursor-pointer"
                      }`}
                    >
                      <input
                        type="checkbox"
                        disabled={pushAll}
                        checked={pushAll || selectedBranches.includes(b)}
                        onChange={() => toggleBranch(b)}
                      />
                      <span className="font-mono">{b}</span>
                    </label>
                  ))
                )}
              </div>

              <div className="border-t border-zinc-800 pt-2 flex items-center gap-4 text-xs text-zinc-300">
                <label className="flex items-center gap-1.5 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={pushAll}
                    onChange={(e) => setPushAll(e.target.checked)}
                  />
                  <code>--all</code>
                </label>
                <label className="flex items-center gap-1.5 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={pushTags}
                    onChange={(e) => setPushTags(e.target.checked)}
                  />
                  <code>--tags</code>
                </label>
              </div>
            </>
          )}

          {error && <div className="text-xs text-rose-400">{error}</div>}
          {resultMsg && (
            <div className="text-xs text-emerald-400 whitespace-pre-wrap">{resultMsg}</div>
          )}

          <div className="flex justify-end gap-2">
            <button
              type="button"
              className="btn-secondary text-xs px-2.5 py-1"
              onClick={() => setIsOpen(false)}
            >
              Close
            </button>
            <button
              type="button"
              className="btn-primary text-xs px-2.5 py-1"
              disabled={pushing || (!pushAll && !pushTags && selectedBranches.length === 0)}
              onClick={() => void handlePush()}
            >
              {pushing ? "Pushing..." : "Push"}
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

