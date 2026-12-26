# Working on Solin

Read the relevant [technical reference](docs/README.md) and [verification guidance](CONTRIBUTING.md#verification) before changing a contract. Use [solin-desktop](.agents/skills/solin-desktop/SKILL.md) for desktop interactions and [solin-translation](.agents/skills/solin-translation/SKILL.md) for UI catalogs and terminology. Open the relevant SKILL.md directly if your client does not discover repository skills.

## Before editing

- Inspect the current tree, applicable instructions, existing environment, call sites and tests. Preserve unrelated work. Reproduce bugs first and capture observable regressions when practical.
- Keep features vertical. Python owns domain logic, I/O and service lifetimes. QML owns visual state, layout and interaction. Wire dependencies at composition boundaries. Keep OS APIs behind platform adapters.
- Protect the GUI thread. Use signals, model notifications and worker-owned resources for expensive operations. Consider failure, cancellation, reentry and teardown alongside normal operation.
- Fix the underlying contract and migrate all internal consumers together. Preserve user data across schema changes. Remove obsolete paths and failed experiments.

## Delivery

- Follow [verification](CONTRIBUTING.md#verification). Give the happy path, edge cases and failures equal attention when verifying the contract. Avoid coupling tests to translated phrases, arbitrary child order or timing sleeps. Keep dynamic Qt typing at the boundary. Document narrow stub exceptions.
- Use the existing interpreter when supplied. Never synchronize a project into a shared environment. Update the lock with dependency changes. Keep generated Qt resources current.
- Keep code, comments, shared instructions, commits and technical documentation in English. Use Conventional Commits when asked to commit. Keep local paths, personal configuration and unrelated product references out of the repository.
- Report checks, platforms, skipped cases, measured results and remaining risks. Separate observations from hypotheses. Avoid absolute performance claims.

## Keep guidance current

1. Update the relevant documentation in the same change as a public contract. Preserve accepted ADRs as historical decisions. Keep repository-wide conventions here.
2. Update an existing skill when its recurring workflow changes or leads to an incorrect decision. Prefer links to the source of truth. Remove obsolete references.
3. Add a skill under `.agents/skills/<name>/SKILL.md` when a recurring task has a distinct trigger, procedure and verification method. A single bug or new screen rarely warrants a separate skill. Keep the core portable using the [Agent Skills specification](https://agentskills.io/specification).
4. Check names, descriptions, paths, commands and links. Validate with a compatible skill validator when available. Try a realistic request, a boundary case and a similar request outside the scope. Report what was actually evaluated.

These instructions apply within this repository. They do not grant permission to publish, change global settings or send data externally.
