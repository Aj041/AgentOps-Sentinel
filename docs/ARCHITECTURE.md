# Architecture and design

AgentOps Sentinel uses an evidence-first feedback loop. The diagrams describe the implemented backend and intended integrated target/dashboard topology. Infriqa deployment of that topology remains pending; the local controlled demo uses a simulated provider and virtual clock.

## 1. System architecture

```mermaid
flowchart LR
    User[Application user] --> Target[Target RAG and tool agent]
    Target --> Client[Config and telemetry client]
    Client -->|App bearer; sanitized telemetry| API[FastAPI v1]
    API -->|Active version| Client
    Client -->|Last-known-good settings| Target
    Operator[Human operator] --> Dashboard[React dashboard / server proxy]
    Dashboard -->|Scoped API access| API
    Operator -->|Privileged approval| API
    API --> Detect[Deterministic detectors]
    Detect --> DB[(SQLite: incidents, telemetry, versions, reports)]
    API --> Investigator[Bounded tool-calling investigator]
    Investigator -->|Native function calls| Provider[Groq / OpenAI / simulated mock]
    Investigator --> Tools[Metrics, traces, TF-IDF runbooks, proposal validator]
    Tools --> DB
    API --> Replay[Isolated replay engine]
    Replay --> Catalog[Pinned synthetic fixtures]
    Replay --> DB
    API --> Apply[Approval and version transaction]
    Apply --> DB
    Monitor[Verification monitor] --> DB
    Monitor -->|Rollback when gates fail| Apply
    API --> Logs[Structured stdout]
    Monitor --> Logs
    Logs -. Deployment collection pending .-> Infriqa[Infriqa operations]
```

SQLite is the durable storage boundary. Tools receive application-scoped evidence and the investigator cannot write an active configuration. The trusted replay bridge resolves catalog IDs to reviewed synthetic inputs. The dashboard is an operator-facing client, and its full integration is still being validated.

## 2. Agent workflow

```mermaid
flowchart TD
    Start[Operator starts eligible incident] --> Load[Load incident, settings version, evidence aliases]
    Load --> Budget{Time and token budget available?}
    Budget -->|Yes| Model[Request native tool selection from provider]
    Budget -->|No| Fail[Persist failed investigation; review required]
    Model --> Check{Valid response and reported usage?}
    Check -->|No| Fail
    Check -->|Yes| Choice{Tool calls requested?}
    Choice -->|Yes| Validate[Validate names, arguments, evidence, tool limit]
    Validate -->|Invalid| Fail
    Validate -->|Valid| Execute[Execute selected tools within remaining budget]
    Execute --> Result[Compact result and server-side evidence mapping]
    Result -->|More inference needed| Budget
    Choice -->|No| Final{Valid evidence-backed proposal and report?}
    Final -->|Yes| Proposed[Persist proposal bound to configuration version]
    Final -->|No| Fail
    Execute -->|Deadline or tool failure| Fail
```

Tools are `query_metrics`, `get_traces`, `search_runbooks`, and `propose_config_change`. The model selects tools for the real providers; mock choices are deterministic by incident category. The loop permits up to three inference requests and six tool executions. Missing usage, failed validation or depleted budgets stop execution. Real Groq tool selection has been observed; complete genuine proposal generation remains unverified.

## 3. Incident lifecycle

The states below reflect the centralized transition table. `REVIEW_REQUIRED` is an escalation state; it permits controlled transitions in the backend state machine, but a general-purpose public state mutation endpoint is unavailable. The normal start-investigation API currently requires `DETECTED`.

```mermaid
stateDiagram-v2
    [*] --> DETECTED
    DETECTED --> INVESTIGATING
    DETECTED --> REVIEW_REQUIRED
    DETECTED --> REJECTED
    INVESTIGATING --> PROPOSED
    INVESTIGATING --> REVIEW_REQUIRED
    INVESTIGATING --> RESOLVED
    INVESTIGATING --> REJECTED
    PROPOSED --> REPLAYED
    PROPOSED --> REVIEW_REQUIRED
    PROPOSED --> REJECTED
    REPLAYED --> AWAITING_APPROVAL
    REPLAYED --> REJECTED
    REPLAYED --> REVIEW_REQUIRED
    AWAITING_APPROVAL --> APPLIED
    AWAITING_APPROVAL --> REJECTED
    AWAITING_APPROVAL --> REVIEW_REQUIRED
    APPLIED --> VERIFYING
    APPLIED --> ROLLED_BACK
    APPLIED --> REVIEW_REQUIRED
    VERIFYING --> RESOLVED
    VERIFYING --> ROLLED_BACK
    VERIFYING --> REVIEW_REQUIRED
    REVIEW_REQUIRED --> INVESTIGATING
    REVIEW_REQUIRED --> REJECTED
    REVIEW_REQUIRED --> RESOLVED
    RESOLVED --> [*]
    ROLLED_BACK --> [*]
    REJECTED --> [*]
```

Repeated detector runs add only distinct evidence IDs to an active incident group. They preserve lifecycle state and update occurrence counts transactionally. `RESOLVED`, `ROLLED_BACK` and `REJECTED` are terminal for that incident.

## 4. Replay verification

```mermaid
flowchart TD
    P[Validated proposal with version binding] --> Eligibility{Current version and eligible replay?}
    Eligibility -->|No| Review[Review required / conflict]
    Eligibility -->|Yes| Inputs[Load app-scoped ordered replay IDs]
    Inputs --> Resolve[Validate arithmetic or trusted RAG fixture references]
    Resolve --> B[Baseline context: current configuration]
    Resolve --> C[Candidate context: proposed settings]
    B --> Compare[Aggregate independent outcomes]
    C --> Compare
    Compare --> Gates{All mandatory policy gates pass?}
    Gates -->|Yes| Await[Await human approval]
    Gates -->|No| Reject[Reject candidate]
    Compare -->|Failure or insufficient evidence| Review
    Await --> Decision{Human approves?}
    Decision -->|No| Reject
    Decision -->|Yes| Atomic[Revalidate and apply new configuration version]
```

Both contexts use the same ordered workload, separate caches and provider state. Correctness is evaluated independently of the investigator. RAG uses pinned catalog hashes and recorded tool output. Virtual-clock mock latency and estimated token consumption are labelled simulated. Replay does not change the active configuration.

## 5. Automatic rollback and adoption

```mermaid
sequenceDiagram
    participant O as Human operator
    participant S as Sentinel API
    participant DB as SQLite configuration history
    participant T as Target client
    participant M as Verification monitor
    O->>S: Approve eligible proposal and replay
    S->>DB: Atomically create N+1 and set active pointer
    T->>S: Fetch active version
    S-->>T: N+1 configuration
    T->>S: Post-approval telemetry + quality / origin evidence
    M->>DB: Evaluate N+1 within 120-second window
    alt All gates pass with sufficient samples
        M->>DB: Mark resolved; keep N+1
    else Safety failure, failed gates or deadline
        M->>DB: Check remediation still owns active pointer
        alt N+1 still active
            M->>DB: Create N+2 with restored N settings
            T->>S: Fetch N+2; emit labelled adoption evidence
            M->>DB: Record rollback adoption when observed
        else Another version is active
            M->>DB: Mark review required; preserve newer version
        end
    end
```

Rollback is a new immutable version, with a new parent and restored settings. The stored pointer change and target adoption are separate facts. The monitor requires operational Sentinel and SQLite availability.

## Design references

- [HTTP API and lifecycle contracts](API_CONTRACTS.md)
- [Security and execution limits](SECURITY_OPERATIONS.md)
- [Submission results and observed failure modes](SUBMISSION_RESULTS.md)
