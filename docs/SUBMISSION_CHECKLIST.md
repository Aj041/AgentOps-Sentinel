# Hackathon submission checklist

**Deadline: December 20, 2026.** This checklist maps the documented Design → Build → Operate stages to practical judging dimensions. Official scoring weights, exact rubric wording and final portal requirements are not present in the available repository evidence. Confirm them against the challenge materials before submission; the mapping below is preparatory and does not assert official scores.

## Judging evidence matrix

| Judging dimension (working mapping) | Evidence to present | Status and owner |
| --- | --- | --- |
| Design — problem clarity and relevance | README problem/solution, reliability risks and intended users | Draft ready • both owners review |
| Design — system architecture, feasibility and Infriqa use | Five Mermaid diagrams, Infriqa design/revision and preflight evidence | Architecture ready; updated Studio evidence pending • Person 2 |
| Build — functionality and agentic AI | Genuine native Groq tool events, four tool schemas, deterministic detections, replay API, approval and rollback | Backend evidence ready; real validated proposal pending • Person 1 |
| Build — engineering quality and responsible design | Scoped credentials, strict validation, budgets, versioning, test results and code history | Backend ready; integrated test/CI evidence pending • both |
| Build — usable application | Observable metrics, incidents, investigation and replay views, approval and verification screens | Integrated dashboard acceptance pending • Person 2 |
| Operate — measurable reliability and safety | Scenario results, expected rejection, failed quality gate, automatic versioned rollback | Controlled evidence ready; full benchmark and adoption pending • both |
| Operate — deployment and observability | Infriqa build/deploy, healthy service URL, persistent database, logs/metrics, client adoption and rollback demonstration | Last preflight blocked; hosted acceptance pending • Person 2 |
| Presentation — communication, reproducibility and provenance | Five-minute script, setup instructions, source and evidence links | Drafts ready; video capture, upload and review pending • both |

## Before recording and submission

### Design

- [x] Problem statement, solution and scope documented.
- [x] Architecture, investigator, lifecycle, replay and rollback diagrams prepared.
- [x] Security controls and execution limits documented.
- [ ] Capture or confirm latest sanitized Infriqa architecture revision, design history and deployment workflow screenshots (Person 2).
- [ ] Confirm official judging criteria, required tool usage, eligible deployment alternatives, video duration and submission portal fields (both).

### Build

- [x] Backend contracts and examples available.
- [x] Fresh complete backend verification has 141 passing tests (81.33 s); pip and diff checks passed.
- [x] Genuine Groq native tool execution evidence preserved; failed proposal outcome disclosed.
- [x] Scenario-aware mock investigator and catalog-backed target replay integrated in backend.
- [ ] Fix repeated-question correctness, runaway completion and fallback snippet equivalence (Person 2; coordinate schema/protocol changes with Person 1).
- [ ] Reconcile final `bench/thresholds.yaml`, fixture sample counts and five-scenario runner with backend policy. Run and capture actual results, including held-out verification without tuning or weakening gates.
- [ ] Validate dashboard nested replay report mapping, timeline IDs, scoped authorization, atomic approval and read-only rollback status. Clearly label fixture-mode screens.
- [ ] Run complete integrated backend + client + target + dashboard suites, build and GitHub Actions. Record exact counts, commit SHA and CI run evidence.
- [ ] Review PRs; agree final integrated revision and source repository accessibility. No automatic merge or push as part of documentation.

### Operate

- [x] Recorded controlled unique-query rejection and rate-limit replay pass.
- [x] Recorded controlled post-approval rate-limit quality failure and automatic rollback v2 → v3.
- [ ] Demonstrate all five benchmark acceptance outcomes; record which fail and retain raw sanitized measurements.
- [ ] Show adopted config version and matching labelled telemetry, successful verification and repeatable rollback adoption. Run the planned traffic-shift scenario after replay eligibility is achieved.
- [ ] Complete Infriqa deployment or verify eligible fallback under official rules. Capture actual service URL, revision, health/readiness bodies, deployment logs and runtime status.
- [ ] Confirm secrets configured outside Git; no credentials in frontend bundles, logs or recording; verify app scopes, TLS, persistent SQLite storage and restart recovery.
- [ ] Verify packaged `sentinel/`, target/client modules, runbooks and complete fixture catalog. Ensure structured log retention and monitor availability.
- [ ] Confirm outbound provider access only if needed and authorized; use archived genuine Groq evidence otherwise.

### Deliverables

- [x] Updated [README](../README.md).
- [x] [Architecture](ARCHITECTURE.md) and [security/operations](SECURITY_OPERATIONS.md).
- [x] [Actual evidence and limitations](SUBMISSION_RESULTS.md), including links to raw JSON records.
- [x] [Five-minute walkthrough script](WALKTHROUGH_SCRIPT.md).
- [ ] Record, review and upload the final five-minute video with accurate evidence captions.
- [ ] Add final benchmark results and deployment URL (if verified), final CI status, group/team details and any mandatory submission fields.
- [ ] Confirm repository visibility/access, final revision and evidence links; scrub recorded or uploaded material for secrets and sensitive inputs.
- [ ] Submit before the deadline and retain confirmation of receipt.

This checklist is intentionally status-based. Leave blocked or unavailable outcomes visible, and update completed boxes only against recorded evidence.
