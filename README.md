# temporal-lang-graph

Proof of concept: running a **[LangGraph](https://langchain-ai.github.io/langgraph/)** agent graph on **[Temporal](https://temporal.io/)** for durable, fault-tolerant execution.

## The idea

LangGraph is great at describing an agent: state schema, nodes, edges, conditional routing, loops. But a plain LangGraph run lives in one process — if that process dies mid-run, the agent's progress is gone, and every LLM/tool call is retried from scratch (or not at all).

Temporal solves exactly that problem, so this POC splits responsibilities:

| Concern | Owner |
|---|---|
| Agent shape: state, nodes, edges, loops | LangGraph (`StateGraph`) |
| Executing each step durably, with retries | Temporal activities |
| Surviving worker crashes / resuming mid-graph | Temporal workflow replay |
| Live progress, history, observability | Temporal (queries + Web UI) |

The compiled LangGraph graph runs **inside a Temporal workflow**. Each graph node's body is just a `workflow.execute_activity(...)` call, so all real work (LLM calls, tools, network I/O) happens in activities:

- Every completed node/activity result is persisted in workflow history. If the worker crashes, a new worker replays history and resumes exactly where the graph left off — completed LLM calls are **not** re-executed.
- Failed activities are retried automatically with backoff — an Ollama hiccup, a timeout, or (with `POC_SIMULATE_FAILURE=true`) an artificial first-attempt failure in `research_topic`; the graph never notices.
- The graph's conditional edge (`grade` → back to `research`, or on to `write`) and parallel fan-out (`asyncio.gather` over one activity per topic) work unchanged, because LangGraph's orchestration is deterministic when its nodes are.

### The demo graph

A small "research agent". The model runs locally via [Ollama](https://ollama.com) — `qwen3:14b` by default (same setup as [temporal-local-agent](https://github.com/anthonywittig/temporal-local-agent)), overridable with `$OLLAMA_MODEL`; server address with `$OLLAMA_BASE_URL`; thinking is off by default (`OLLAMA_THINK=true` to enable — qwen3's reasoning phase multiplies latency several times over). The `plan` and `grade` nodes use Ollama's structured outputs (a JSON schema in the `format` field) to get parseable topics/verdicts out of the model:

```
START → plan → research → grade ──(needs_more)──► research   (loop)
                             └──(sufficient)───► write → END
```

## Layout

```
poc/
  shared.py      # task queue name + dataclasses for activity inputs/outputs
  activities.py  # the failure-prone work: LLM calls to Ollama (qwen3:14b)
  workflow.py    # LangGraph StateGraph built + streamed inside the workflow
  runner.py      # workflow sandbox config (passthrough for langgraph et al.)
  worker.py      # Temporal worker hosting workflow + activities
  starter.py     # kicks off a workflow and prints the answer
scripts/         # start/stop/status/destroy for the local stack
tests/
  test_workflow.py  # end-to-end test against a local in-memory Temporal server
```

## Prerequisites

- Python 3.10+ ([uv](https://docs.astral.sh/uv/) recommended)
- [Temporal CLI](https://docs.temporal.io/cli) (`brew install temporal`)
- [Ollama](https://ollama.com) (`brew install ollama`) — `make start` pulls `qwen3:14b` if it's missing

## Running

```sh
make start    # Temporal dev server + Ollama + worker (idempotent; pulls the model if missing)
make status   # show what's running
make run QUESTION="How does durable execution help agentic workflows?"
make stop     # stop what `make start` started
make destroy  # stop everything and delete local state (workflow history!)
```

`make start` records PID files under `.run/` and only ever manages processes
it started — a Temporal server or Ollama you're already running elsewhere is
detected and left alone. Logs land in `.run/*.log`; the Temporal UI is at
http://localhost:8233.

If you'd rather run the pieces by hand, it's three long-lived processes:
`temporal server start-dev --db-filename .temporal.db`, `ollama serve`, and
`python -m poc.worker` — then `python -m poc.starter "your question"`.

Watch a run in the Temporal Web UI: you'll see one activity per LangGraph node execution, including any retried attempts and extra `research` rounds triggered by the grading loop (capped at `MAX_REVISIONS`). The workflow also exposes a `current_node` query for live progress. Set `POC_SIMULATE_FAILURE=true` on the worker to make the first `research_topic` attempt fail artificially and watch Temporal retry it.

### Tests

No Temporal server or Ollama needed — the test downloads an in-memory Temporal dev server and stubs Ollama with a local HTTP server speaking the `/api/chat` shape:

```bash
make test
```

## Gotchas (the actual lessons of this POC)

Temporal workflows must be deterministic and run in a sandbox; LangGraph mostly cooperates, with three caveats found while building this:

1. **Sandbox passthrough** (`poc/runner.py`): `langchain_core` lazily imports its tracing stack (`langsmith` → `httpx` → `zstandard`), which reads `os.environ` at import time and gets rejected by the sandbox. Marking `langgraph`/`langchain_core`/`langsmith` (and friends) as passthrough modules fixes this — safe because the workflow only uses them for routing; all side effects live in activities.
2. **Everything async**: LangGraph runs *sync* node/router functions via `run_in_executor`, which Temporal's deterministic event loop doesn't implement. Every node **and** every conditional-edge router must be `async def`.
3. **No LangGraph checkpointer needed**: Temporal's workflow history *is* the checkpoint. The graph is compiled without a checkpointer; durability comes from activity results being replayed from history.

Trade-off to know: the graph topology becomes part of the workflow's deterministic code, so changing the graph while runs are in flight needs the usual Temporal versioning care (`workflow.patched`, worker versioning). If per-node durability isn't needed, a simpler integration is to run the whole `graph.ainvoke()` inside a single activity — one retryable unit, no sandbox concerns, but a crash re-runs the whole graph.
