# AAP Chat - Google ADK + Chainlit

Chat UI that collects VM parameters and provisions VMs via Ansible Automation Platform.

Two-agent setup:
- **form_collector** — talks to the user, validates input
- **aap_worker** — calls AAP MCP server to launch templates and monitor jobs

![demo](doc/images/2026-03-09%2021-26-35.gif)

## Prerequisites

- Python 3.12+
- AAP 2.6+ with MCP server enabled
- Google API key (Gemini)

## AAP setup

1. Deploy the MCP server on your AAP instance — see `kube/mcp-server.yaml` for the CRD example
2. Make sure `allow_write_operations: true` is set in the CR spec (needed to launch templates)
3. Create a dedicated user/role with access to **one job template only** — the VM provisioning template. Do not give broad access.
4. Create a Personal Access Token for that user: **Settings > Tokens > Create Token**
5. Copy the token — you'll use it as `MCPTOKEN`

## Run

```bash
cp .env.example .env
# edit .env with your values
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
chainlit run app.py
```

## .env

```
GOOGLE_API_KEY=...          # Gemini API key
MCP_SERVER_URL=https://...  # AAP MCP endpoint (Streamable HTTP, /mcp)
MCPTOKEN=...                # AAP personal access token
VERIFY_TLS=false            # set to false for self-signed certs
```
