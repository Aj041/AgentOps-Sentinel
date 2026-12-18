# AgentOps Sentinel — Replay Fixtures & Benchmarks (`bench/`)

All fixtures under `bench/fixtures/` are **synthetic MOCK data** generated deterministically from fixed seeds using `target_app.corpus.SyntheticCorpus` (pinned corpus version `sentinel-synthetic-v1`). Never hand-edit generated fixture files.

## Dev / Held-Out Split (75% / 25%)

- **Development split (`60` cases per scenario, seeds `1001`–`1004`):**
  - `repeated_questions.json`
  - `unique_questions.json`
  - `loop_cases.json`
  - `ratelimit_cases.json`
- **Held-out split (`20` cases per scenario, seeds `9001`–`9004`):**
  - `repeated_questions_HELD_OUT.json`
  - `unique_questions_HELD_OUT.json`
  - `loop_cases_HELD_OUT.json`
  - `ratelimit_cases_HELD_OUT.json`

### Why `*_HELD_OUT.json` Must Not Be Used During Tuning
Tuning detector thresholds, investigator prompts, runbooks, or remediation policies on held-out cases invalidates evaluation by leaking test cases into development. Use **only** the development split during tuning and debugging. Reserve `*_HELD_OUT.json` exclusively for final verification and benchmark reporting.

## Regenerating Fixtures

```bash
python -m bench.make_fixtures
```

This regenerates all 8 fixture JSON files and updates `bench/fixtures/MANIFEST.json` (which records counts, seeds, corpus version, generation date, and SHA-256 hashes of every file so reviewers can verify nothing was tampered with after tuning).

## Verification Checks

Run the fixture integrity, determinism, zero-leakage, and sanitizer scan suite:

```bash
pytest -q bench/tests
```
