"""Start a LangGraph-on-Temporal workflow and print the result.

Usage:
    python -m poc.starter "How does durable execution help agentic workflows?"
"""

import asyncio
import sys
import uuid

from temporalio.client import Client

from poc.shared import TASK_QUEUE
from poc.workflow import LangGraphResearchWorkflow


async def main() -> None:
    question = (
        sys.argv[1]
        if len(sys.argv) > 1
        else "How does durable execution help agentic workflows?"
    )
    client = await Client.connect("localhost:7233")
    handle = await client.start_workflow(
        LangGraphResearchWorkflow.run,
        question,
        id=f"langgraph-research-{uuid.uuid4()}",
        task_queue=TASK_QUEUE,
    )
    print(f"Started workflow {handle.id}")
    print(f"Current node: {await handle.query(LangGraphResearchWorkflow.current_node)}")
    result = await handle.result()
    print("\n=== Final answer ===")
    print(result)


if __name__ == "__main__":
    asyncio.run(main())
