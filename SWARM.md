# Agent Swarm Runtime

The two survival agents can now delegate independent work to bounded background
worker agents. The parent remains responsible for accepting and integrating the
results.

## Runtime model

- `orchestrator.py` manages the worker registry, task state, budgets and
  lifecycle.
- `subagent_worker.py` executes exactly one queued worker in a separate process.
- `orchestrator.db` stores worker state, results, token usage and events.
- `subagent.log` stores worker process output and is ignored by Git.
- Each parent can run up to three workers concurrently by default.
- The global limit is six workers.
- A batch can contain up to five worker specifications.
- A worker expires after 900 seconds by default.
- Workers cannot spawn more workers.
- Workers have no shell, browser, email, financial or publish tools.

## Agent tools

### `spawn_agents`

Queues a batch of independent workers:

```json
{
  "specs": [
    {"role": "planner", "task": "Build an implementation plan."},
    {"role": "reviewer", "task": "Review risks and missing tests."}
  ]
}
```

### `wait_for_subagents`

Waits for selected workers and returns status, error and result fields.

### `list_subagents`

Returns recent workers, optionally filtered by state.

### `cancel_subagent`

Stops a queued or running worker. The cancellation is recorded in the worker
event log.

## State and budgets

Worker states are:

```text
pending -> running -> succeeded
                   -> failed
                   -> timed_out
                   -> canceled
```

Every worker reserves tokens before launch. Actual worker usage is merged into
the parent's `vitals.json` after completion. A spawn request is rejected if the
remaining daily token budget cannot cover the batch reservation.

## Configuration

```env
SUBAGENT_ENABLED=true
SUBAGENT_MODEL=
SUBAGENT_MAX_BATCH=5
SUBAGENT_MAX_PER_PARENT=3
SUBAGENT_MAX_CONCURRENCY=6
SUBAGENT_TTL_SECONDS=900
SUBAGENT_RESERVED_TOKENS=6000
SUBAGENT_MAX_OUTPUT_TOKENS=1800
```

An empty `SUBAGENT_MODEL` uses the parent's `LLM_MODEL`.

## Dashboard API

The authenticated agent dashboards expose:

```text
GET  /api/subagents
GET  /api/subagents/{agent_id}
POST /api/subagents/{agent_id}/cancel
```

The main dashboard state and Arena state also include live worker counts.

## Operational checks

```bash
cd /workspace
python3 -m unittest tests.test_survival_features -v
python3 -m py_compile orchestrator.py subagent_worker.py tools.py agent.py
```

SQLite is kept in rollback-journal mode so Arena can take a consistent read-only
snapshot from the workspace mount.
