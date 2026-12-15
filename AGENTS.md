# AgentOps Sentinel

Two-person project for the Infriqa Design. Build. Operate. Challenge. Submission is due December 20, 2026.

## Architecture

- Use Python 3.13, FastAPI and SQLite in `sentinel/`. Keep anomaly detection deterministic. Use a custom tool-calling orchestrator and TF-IDF runbook retrieval.
- Keep the versioned configuration consumer in `client/` with a last-known-good fallback. Isolate the sample service in `target_app/`, fault scenarios in `faults/` and benchmarks in `bench/`.
- Use React, Vite, Tailwind CSS and Recharts for `dashboard/`.
- Use pytest in `tests/`, GitHub Actions for CI, Docker for packaging and Infriqa for deployment and operations.

## Permanent safeguards

- Limit each incident investigation to three LLM calls total, including retries. Enforce strict token budgets, timeouts and bounded retries.
- Persist execution logs and token usage. Store sanitized replayable inputs separately from telemetry. Keep secrets and sensitive inputs out of logs and Git. Use scoped API authentication and secure secret storage.
- Block deployment unless replay succeeds and a human approves the proposed remediation. Apply versioned changes, verify live recovery and roll back automatically on failed verification.
- Never fabricate benchmark results. Label mock-provider and real-provider results separately. Keep sanitized evidence in `docs/evidence/`.

## Workflow

1. Inspect the working tree and preserve existing work. Implement only the explicitly requested phase.
2. Use the existing `.venv`. Install only necessary dependencies. Update setup instructions when commands change.
3. Run `python -m pytest -q` with the virtual environment interpreter and verify the affected behavior locally before proceeding. Report actual results and any unverified steps.
4. Stop after each phase until the user explicitly requests the next one. Never automatically commit, push or merge.

## Team ownership

- Person 1 works on backend and owns backend development and agentic AI, sentinel/, tests/backend/, existing backend tests, requirements.txt, AGENTS.md and docs/API_CONTRACTS.md with its JSON fixtures.
- Person 2 works on frontend-infra and owns client/, target_app/, dashboard/, faults/, bench/, Docker, CI/CD and Infriqa deployment.
- Keep main stable. Integrate all changes through reviewed pull requests. Coordinate shared files and dependencies with both owners. Report breaking API changes before implementing them and keep published contracts stable.
- Verify replay in isolation. Preserve persistent execution evidence. Configuration history is immutable and restores must advance the version.
