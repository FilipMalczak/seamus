# DISCARDED: Keep Logfire Telemetry and Reject LangSmith Migration

Date: 2026-11-27

## Status

Accepted (rejected the migration, accepted the outcome)

## Context

We evaluated replacing Pydantic Logfire ([0005-logfire-integration.md](./0005-logfire-integration.md), [0020-logfire-telemetry-config-and-prompt-scrubbing.md](./0020-logfire-telemetry-config-and-prompt-scrubbing.md)) with LangSmith in an exploratory branch (`DISCARDED-langsmith-telemetry`).

During the spike, LangSmith proved underwhelming and required disproportionate effort for the value provided:

- **Configuration fragility**: Reserved `LANGSMITH_AGENT_*` variables (such as `LANGSMITH_AGENT_ENVIRONMENT` without `LANGSMITH_AGENT_ID`) caused `LangChainTracer` `EnvAddressError` failures that silently dropped runs, and `format: raw` Docker Compose env loading required extra care around endpoints.
- **Reasoning visibility gaps**: OpenAI-compatible/OpenRouter reasoning emitted via `additional_kwargs["reasoning_content"]` did not render natively in LangSmith without reshaping streamed chunks into structured `content` blocks, and even then offered less straightforward end-to-end observability than Logfire's OpenTelemetry integration.
- **Scope mismatch**: LangSmith lacks out-of-the-box FastAPI/system observability compared to Logfire's unified trace and span model.

## Decision

Keep Pydantic Logfire as Seamus's telemetry and observability backend on `master`, and do not merge the LangSmith migration (`DISCARDED-langsmith-telemetry`).

## Consequences

- `master` retains Logfire instrumentation, configuration, and tests unchanged.
- The exploratory LangSmith work remains preserved for reference on local branch `DISCARDED-langsmith-telemetry`.

