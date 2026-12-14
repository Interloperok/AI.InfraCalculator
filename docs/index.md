# Documentation Index

This directory contains the current project documentation set.

## Core docs

- `docs/getting-started.md` — local/dev/prod setup, Python 3.14 + uv workflow, and verification commands.
- `docs/architecture.md` — backend/frontend architecture and request flow.
- `docs/ci.md` — CI/CD trigger matrix, job behavior, and enablement steps.
- `docs/releases.md` — release process, semantic versioning, and citation workflow.
- `docs/release-checklist.md` — final OSS release readiness checklist and dry-run log.
- `docs/testing/core-math-scope.md` — definition of critical core math coverage scope.

## Planning and migration docs

- `docs/implementation-plan.md` — atomic implementation plan (scope/spec for milestones).
- `docs/milestones.md` — execution index of milestones (status + dependencies + verification).
- `docs/tooling-matrix.md` — tool inventory and where each tool runs.
- `docs/doc-structure.md` — target documentation structure proposal.
- `docs/mig-feasibility.md` — NVIDIA MIG profile catalog, sizing constraints, and two-phase rollout (frontend hint → backend MIG-aware sizing).
- `docs/adr/0001-toolchain-standardization.md` — ADR for Python 3.14 + uv + pyproject standard.
- `docs/baseline-inventory.md` — baseline repository inventory before refactoring.
- `docs/ROADMAP.md` — planned calculator features (section «Запланировано»).
- `docs/reviews/2026-12-sizing-decisions.md` — FLD-SZ findings: decision → calculator change (PR) → status.

## Quick references

- getting started: see `docs/getting-started.md`
- architecture: see `docs/architecture.md`
- ci/cd: see `docs/ci.md`
- release/citation: see `docs/releases.md` and `CITATION.cff`
- release readiness: see `docs/release-checklist.md`
- coverage targets and scope: see `docs/testing/core-math-scope.md`
