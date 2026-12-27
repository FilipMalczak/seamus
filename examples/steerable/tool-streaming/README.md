# Spaced Tool Output — Steerable Queue

A ready-to-import `steerable` queue for manually observing how the sandbox `execute` tool streams shell stdout and stderr. The scripted command prints a line on each stream, sleeps for three seconds, and repeats, making any buffering or separately delivered output pushes easy to notice.

## How to Run in the Web UI

1. Create an Agent (or Session) with **Model & Inference → Format** set to `steerable`.
2. Open the **Inspector → Steerable** sub-tab.
3. Click **Import Queue (JSON)** and select `01-spaced-stdout-stderr.json`. Use **replace** when replaying.
4. Send any prompt (for example, `"Run the output streaming demo"`).
5. Expand the `execute` tool card while it runs and watch for `stdout tick N` and `stderr tick N` lines. Each pair is separated from the next by a three-second sleep; the completion message arrives after the tool returns.

## What to Observe

The command emits both stdout and stderr on each iteration, then sleeps three seconds:

```sh
for i in 1 2 3; do
  echo "stdout tick $i"
  echo "stderr tick $i" >&2
  sleep 3
done
echo 'stdout done'
echo 'stderr done' >&2
```

Observe whether each stream's lines appear as distinct live updates, whether stdout and stderr retain their separate stream labels, and whether output is instead buffered until the whole command exits. This scenario is a manual probe of the execute/sandbox output path; it does not assume that each shell `echo` maps one-to-one to an SSE event.
