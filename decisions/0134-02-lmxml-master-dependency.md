# 0134-02. Follow LMXML Master for the Seamus Dependency

Date: 2026-12-22

## Status

Accepted

## Context

Seamus is the primary consumer of LMXML and shares its maintainer. Its prompt serialization depends on LMXML behavior that is still being developed upstream, so consuming only the published PyPI release delays integration with that work. Existing prompt and skill architecture is documented in [0018-dynamic-system-prompt-architecture.md](./0018-dynamic-system-prompt-architecture.md), [0048-native-lmxml-skills-system.md](./0048-native-lmxml-skills-system.md), and [0049-native-lmxml-todo-planning.md](./0049-native-lmxml-todo-planning.md).

## Decision

Declare LMXML as a Git dependency on `https://github.com/filipmalczak/lmxml`, following branch `master`, instead of depending on the PyPI version. The declaration tracks the branch when the lock is refreshed; it must not hard-code a commit or tag.

Keep the standard `uv.lock` lockfile. It records the resolved Git commit so installs from a given lock remain reproducible. Refreshing the lock resolves the then-current `master` tip. Thus branch-following in the project declaration and a commit in the lockfile serve different purposes and are both intentional.

## Consequences

- Seamus can consume unreleased LMXML changes by refreshing its dependency lock.
- A normal locked install remains tied to the commit recorded in `uv.lock` until that lock is updated.
- LMXML upgrades are source-controlled in the project declaration and resolved lockfile; no application-level API change is implied.
- The current master serializer renders simple lists as Markdown bullets rather than indexed `<item>` tags. Prompt consumers and tests must validate the intended structure without assuming one list-rendering form; this is covered by LMXML serialization tests.
