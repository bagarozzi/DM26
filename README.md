# Chores
A model-agnostic, strictly read-first AIOps and maintenance framework combining an LLM-Wiki, Vector RAG, and guardrailed MCP diagnostic tools. Designed to run reproducibly in Google Colab with a fine-tuned small open-weights LLM while remaining plug-and-play for live agents (Google Antigravity, Claude Code) and a real homelab LAN without rewriting tools or knowledge pipelines

## Idea
Self-hosting a single-node Ubuntu homelab server involves managing stateful applications, observability pipelines, UPS hardware, and GitOps automation under tight memory constraints.
Answering architecture questions or diagnosing alerts requires correlating two very different types of information: instance-specific server state (local ports, ZFS bind mounts, RAM contention rules) and high-volume upstream documentation (LogQL/PromQL syntax, container changelogs, CVE advisories).

This application addresses that gap through two operational modes backed by a strict read-only safety boundary:
- **On-Call Incident Triage**: Investigates Grafana alerts (such as immich_machine_learning OOM kills under ZFS ARC pressure, failed Borg backups, UPS battery events from nut_exporter, or CRITICAL Trivy CVEs) by querying Loki logs and Prometheus metrics, consulting local runbooks and upstream docs, and outputting a grounded root-cause analysis with a safe next step.
- **Routine Chores & Living Documentation**: Compiles sanitized infrastructure configs (docker-compose.yml, config.alloy, Ansible playbooks) and a spoken-word architectural walkthrough into a maintainable LLM-Wiki, summarizes Renovate PR breaking changes and Trivy advisories, and previews allowlisted maintenance tasks via --check --diff Ansible dry-runs in Semaphore UI.

## Structure
- `/src`
    - `mcp` : source code for the MCP server
    - `knowledge` : source code to compile the LLM-Wiki, chunk and embed the RAG sources to the vector db
    - `harness` : source code for the swappable agent harness
    - `eval` : source code to evaluate the Colab model
- `/knowledge`
    - `raw` : contains raw documentation from the Homelab and configuration files
    - `wiki` : contains the compiled LLM-Wiki markdown knowledge base
    - `rag_src` : contains the sources where the RAG DB must be built from
    - `rag_db` : contains the RAG DB populated with the chunks from [`rag_src`](./knowledge/rag_src/)
- `/data` : contains mock snapshots to test the Colab model, training and evaluation samples
- `/notebooks` : Colab notebooks

## Architecture
The agent's is based off Qwen3-8B, a small local model without fine-tuning.
The harness uses a two-phase design focused on cognitive offloading. In this way the model avoids making decisions and managing multiple tasks at the same time, focusing instead on generation and reasoning based on the facts provided.

Dividing in phases we can route the model into making easier decisions so it can't allucinate or pollute the context:
    1. Triage and context: loads the wiki index and the manifest into context; then understands the type of user query: wether it's troubleshooting or a direct question about docs.
    2. Gather facts about the user query: the model thinks about an investigation plan
    3. It starts investigating: executes MCP tool calls
    4. Plans queries for the RAG DB: decides wether to query the indexed documentation inside the DB 
    5. Post-evidence:
        a. Retrives the queries from Milvus
        b. Grades and filters the chunks
        c. Passes to the next phase only the docs that are actually relevant
    6. Combines local facts, the passed docs from CRAG and starts full-reasoning, producing the answer.