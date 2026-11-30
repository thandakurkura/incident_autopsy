# Incident Autopsy — Build Progress (PROGRESS.md)

> **Owner:** Human / Runner only (Read-Only for Builder & Tester)

- **Active Phase:** Phase 2 (State Machine, SSE, Kill-Switch, LLM Replay, Investigator & Verifier)
- **Active Runner Report:** None

## Phase Tracker

| Phase | Scope | Builder | Tester | Runner Gate |
| :--- | :--- | :--- | :--- | :--- |
| **Phase 0** | Scaffold, scripts/dev_up.py, .env.example, /health, SQLite init, unbooks/ | [x] | [x] | [x] |
| **Phase 1** | Services, twin semaphore, /admin/*, collector, Detector | [x] | [x] | [x] |
| **Phase 2** | State machine, SSE, kill-switch, Gemini/Replay, Investigator, Verifier | [ ] | [ ] | [ ] |
| **Phase 3** | Planner, Policy Gate, Executor, Validator, Approval API, minimal UI | [ ] | [ ] | [ ] |
| **Phase 4** | Shadow Tester, Skeptic, confidence gate, Scenarios 2, 4, 5 | [ ] | [ ] | [ ] |
| **Phase 5** | Reporter, Postmortem UI, Eval harness + UI, golden replay, README | [ ] | [ ] | [ ] |
