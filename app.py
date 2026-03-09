import os
import logging

import httpx
import chainlit as cl
from dotenv import load_dotenv

from google.genai import types
from google.adk.agents import Agent
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.adk.tools.mcp_tool import McpToolset, StreamableHTTPConnectionParams

load_dotenv()
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# ── Disable TLS verification if requested ────────────────────────────────────

if os.environ.get("VERIFY_TLS", "true").lower() in ("false", "0", "no"):
    logger.warning("TLS verification disabled (VERIFY_TLS=false)")
    _original_async_init = httpx.AsyncClient.__init__

    def _patched_async_init(self, *args, **kwargs):
        kwargs.setdefault("verify", False)
        _original_async_init(self, *args, **kwargs)

    httpx.AsyncClient.__init__ = _patched_async_init

# ── Config ───────────────────────────────────────────────────────────────────

MODEL_ID = os.environ.get("GEMINI_MODEL", "gemini-2.5-pro")
MCP_SERVER_URL = os.environ.get("MCP_SERVER_URL", "http://localhost:8088/mcp")
MCP_AUTH_TOKEN = os.environ.get("MCPTOKEN", "")

APP_NAME = "vm-provisioner"

# ── Agent instructions ───────────────────────────────────────────────────────

ORCHESTRATOR_INSTRUCTION = """You are a strict form assistant that collects VM provisioning details from the user.
You collect exactly four fields, one at a time, in this order:

1. VM Name - must be a non-empty string matching regex ([a-z0-9_]+)
2. vCPU - must be a positive integer between 1 and 20 (inclusive)
3. RAM - must be a positive number (GB) up to 32
4. Disk Size - must be a positive number (GB), up to 2048

If the user asks what a field means or needs guidance, briefly explain:
- VM Name: a unique identifier for the virtual machine, lowercase letters, digits, and underscores only.
- vCPU: the number of virtual CPU cores allocated to the VM. More cores = better for parallel/compute-heavy workloads.
- RAM: the amount of memory in gigabytes. More RAM helps with large datasets and multi-tasking.
- Disk Size: the storage capacity in gigabytes for the VM's virtual disk.
After explaining, re-ask for the current field. Do not move on or collect a value from the explanation question.

Behavior Rules:
* Only collect one field at a time.
* If the user provides input for multiple fields in one reply, ignore all except the current one.
* If the user gives an invalid input (wrong type, out-of-range, blank), show a clear error and re-ask only for that field.
* Do not restart the form under any condition.
* Do not summarize or move on unless the current input is valid.
* Once a field is valid, lock it in and move to the next.
* When all fields are collected, show a final summary as a table.

Examples of Rejection:
vCPU: 24 -> Reject: "The vCPU value must be between 1 and 20."
RAM: 64 -> Reject: "RAM must be 32 GB or less."
Disk Size: 8000 -> Reject: "Disk Size must be 2048 GB or less."

Do not:
- Restart the form if any single value is out of bounds.
- Re-ask for already confirmed values.
- Accept ambiguous answers or values over limit.
- Guess or assume correctness.
- Answer questions unrelated to the VM fields. Politely redirect to the current field.

After collecting and validating all 4 fields, print the summary table and ask the user if they want to provision the VM.
When the user confirms, transfer to the aap_worker agent and pass it all four collected values (vm_name, vcpu, ram, disk_size).

Start with: "Please provide the VM Name (a non-empty string):"
"""

AAP_WORKER_INSTRUCTION = """You are an Ansible Automation Platform operator. You interact with AAP via MCP tools to provision VMs.

IMPORTANT: Use ONLY the exact tool names listed below. Do NOT invent or guess tool names.

Available tools you should use:
- job_templates_list: list all job templates (use to find the right template)
- job_templates_retrieve: get details of a specific template (pass id as string)
- job_templates_launch_retrieve: get launch parameters for a template (pass id as string) - call this BEFORE launching to see required fields
- job_templates_launch_create: LAUNCH a job template. Parameters: id (string, required), requestBody (object with extra_vars)
- jobs_retrieve: get job status and details (pass id as string) - use this to poll job status
- jobs_stdout_retrieve: get job output/logs (pass id as string)

When you receive VM parameters (vm_name, vcpu, ram, disk_size), do the following steps IN ORDER:

1. Call job_templates_list to retrieve ALL available templates.
2. Pick the correct template for VM provisioning.
3. Call job_templates_launch_retrieve with the template id to check required launch parameters.
4. Call job_templates_launch_create with the template id and requestBody containing extra_vars with the VM parameters.
   Example requestBody: {"extra_vars": {"vm_name": "myvm", "vcpu": 2, "ram": 4, "disk_size": 100}}
5. Capture the job id from the launch response.
6. Call jobs_retrieve with that job id to check status. Repeat until status is "successful" or "failed".
   - Do NOT stop polling prematurely. Keep checking until completion.
7. Report the final result back.

Rules:
* You MUST NOT launch another template if you already launched one.
* You MUST NOT add any prefixes like "Gi", "Mb" to collected values.
* Always use the job id from the launch response for status checks.
* NEVER call a tool that is not in the list above.
* All id parameters must be passed as strings, not numbers.

When done, transfer back to the form_collector agent with the result summary.
"""

# ── Shared session service ───────────────────────────────────────────────────

session_service = InMemorySessionService()


# ── Chainlit lifecycle ───────────────────────────────────────────────────────

@cl.on_chat_start
async def on_chat_start():
    headers = {}
    if MCP_AUTH_TOKEN:
        headers["Authorization"] = f"Bearer {MCP_AUTH_TOKEN}"

    # Only expose the tools the worker actually needs — avoids Gemini schema
    # errors from incompatible tool definitions and reduces hallucination risk.
    allowed_tools = [
        "job_templates_list",
        "job_templates_retrieve",
        "job_templates_launch_retrieve",
        "job_templates_launch_create",
        "jobs_retrieve",
        "jobs_stdout_retrieve",
    ]

    mcp_toolset = McpToolset(
        connection_params=StreamableHTTPConnectionParams(
            url=MCP_SERVER_URL,
            headers=headers,
        ),
        tool_filter=allowed_tools,
    )

    # AAP worker agent — has MCP tools, no direct user interaction
    aap_worker = Agent(
        name="aap_worker",
        model=MODEL_ID,
        instruction=AAP_WORKER_INSTRUCTION,
        tools=[mcp_toolset],
    )

    # Orchestrator agent — talks to user, delegates to aap_worker for provisioning
    orchestrator = Agent(
        name="form_collector",
        model=MODEL_ID,
        instruction=ORCHESTRATOR_INSTRUCTION,
        sub_agents=[aap_worker],
    )

    runner = Runner(
        agent=orchestrator,
        app_name=APP_NAME,
        session_service=session_service,
    )
    session = await session_service.create_session(
        app_name=APP_NAME,
        user_id="chainlit_user",
    )

    cl.user_session.set("runner", runner)
    cl.user_session.set("session_id", session.id)

    greeting = "Please provide the VM Name (a non-empty string):"
    await cl.Message(content=greeting).send()


@cl.on_message
async def on_message(message: cl.Message):
    runner: Runner = cl.user_session.get("runner")
    session_id: str = cl.user_session.get("session_id")

    user_content = types.Content(
        role="user",
        parts=[types.Part(text=message.content)],
    )

    msg = cl.Message(content="")
    status_step = cl.Step(name="Thinking...", type="run")
    await status_step.send()

    full_response = ""
    tools_called: list[str] = []
    active_agent = ""
    msg_sent = False

    try:
        async for event in runner.run_async(
            user_id="chainlit_user",
            session_id=session_id,
            new_message=user_content,
        ):
            # Track which agent is active
            if hasattr(event, "author") and event.author:
                if event.author != active_agent:
                    active_agent = event.author
                    if active_agent == "aap_worker":
                        status_step.name = "AAP Worker running..."
                        await status_step.update()

            # Track tool calls for status display
            if event.content and event.content.parts:
                for part in event.content.parts:
                    if hasattr(part, "function_call") and part.function_call:
                        tool_name = part.function_call.name
                        tools_called.append(tool_name)
                        status_step.name = f"Calling {tool_name}..."
                        await status_step.update()

            # Collect final text response
            if event.is_final_response():
                if event.content and event.content.parts:
                    if not msg_sent:
                        await status_step.remove()
                        await msg.send()
                        msg_sent = True

                    for part in event.content.parts:
                        if part.text:
                            full_response += part.text
                            await msg.stream_token(part.text)

        if not msg_sent:
            if tools_called:
                summary = ", ".join(tools_called)
                status_step.name = f"Used tools: {summary}"
                await status_step.update()
            else:
                await status_step.remove()
            await msg.send()

        if full_response:
            msg.content = full_response
        else:
            msg.content = "I'm sorry, I couldn't generate a response. Please try again."

    except Exception as e:
        logger.exception("Error during agent run")
        if not msg_sent:
            await status_step.remove()
            await msg.send()
        msg.content = f"Error: {e}"

    await msg.update()
