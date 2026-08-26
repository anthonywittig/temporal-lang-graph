"""End-to-end test: runs the LangGraph graph under a real (local) Temporal server.

WorkflowEnvironment.start_local() downloads and runs an in-memory Temporal dev
server, so this exercises the actual workflow/activity round trip, including
the simulated activity failure + retry and the grade->research loop.

Ollama is stubbed with a tiny local HTTP server speaking the /api/chat shape,
so the test needs no model download. The stub routes on the structured-output
schema each activity sends (plan wants "topics", grade wants "verdict") and
answers the grade call from the "Revision: N" line in the prompt — needs_more
on revision 0, sufficient afterwards — which drives one trip around the loop.
"""

import json
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from temporalio.client import Client
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from poc import activities
from poc.runner import new_sandbox_runner
from poc.shared import TASK_QUEUE
from poc.workflow import LangGraphResearchWorkflow


class _StubOllamaHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        assert self.path == "/api/chat"
        length = int(self.headers["Content-Length"])
        payload = json.loads(self.rfile.read(length))
        assert payload["model"] == "qwen3:14b"
        assert payload["stream"] is False

        schema_props = (payload.get("format") or {}).get("properties", {})
        user_prompt = payload["messages"][-1]["content"]

        if "topics" in schema_props:
            content = json.dumps({"topics": ["durable execution", "agentic workflows"]})
        elif "verdict" in schema_props:
            if "Revision: 0" in user_prompt:
                content = json.dumps(
                    {"verdict": "needs_more", "followup_topic": "background context"}
                )
            else:
                content = json.dumps({"verdict": "sufficient"})
        else:
            content = f"[qwen3-stub] {user_prompt.splitlines()[-1][:80]}"

        body = json.dumps(
            {"message": {"role": "assistant", "content": content}}
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def stub_ollama(monkeypatch):
    server = ThreadingHTTPServer(("127.0.0.1", 0), _StubOllamaHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("OLLAMA_BASE_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("POC_SIMULATE_FAILURE", "true")
    monkeypatch.delenv("OLLAMA_MODEL", raising=False)
    yield server
    server.shutdown()
    server.server_close()


@pytest.mark.asyncio
async def test_langgraph_workflow_end_to_end(stub_ollama):
    async with await WorkflowEnvironment.start_local() as env:
        client: Client = env.client
        async with Worker(
            client,
            task_queue=TASK_QUEUE,
            workflows=[LangGraphResearchWorkflow],
            activities=[
                activities.plan_research,
                activities.research_topic,
                activities.grade_notes,
                activities.write_answer,
            ],
            workflow_runner=new_sandbox_runner(),
        ):
            question = "How does durable execution help agentic workflows?"
            handle = await client.start_workflow(
                LangGraphResearchWorkflow.run,
                question,
                id=f"test-langgraph-{uuid.uuid4()}",
                task_queue=TASK_QUEUE,
            )
            answer = await handle.result()

    # The write node's answer comes from the (stubbed) model, and it echoes the
    # last research note — which is the loop-triggered follow-up topic, proving
    # the grade->research loop ran.
    assert answer.startswith("[qwen3-stub]")
    assert "background context" in answer
