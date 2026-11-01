# Provide best practices for creating a Telegram LangGraph multi-agent bot specialized in Data Science operations, including competency-based subagents for probability statistics, mathematics, data engineering, databases/BI, time series forecasting, data visualization, machine learning, AI, and Python and R programming.

_Mode: **Long** • 2026-10-25T23:26:37.077789+04:00 • findings: 73 • sources: 66 • revisions: 2_

_Engines: free-proxy · reroute 100 % · judge diversity ok · judged 0/73 · warnings 0_

_Research: 66 sources · coverage min 6 / mean 10.5 · gap waves 3 · compose runs 6_

> **Quality summary**
>
> Overall relevancy: [HIGH] high
> Citations per claim: 1.56
> - Prerequisites & Required Tooling: [LOW] low
> - Core Architecture: Connecting LangGraph to Telegram: [HIGH] high
> - Designing Competency‑Based Subagents for Data‑Science Domains: [HIGH] high
> - State Management, Context Sharing, and Message Routing: [HIGH] high
> - Secure Sandboxed Execution of Python and R Code: [HIGH] high
> - Monitoring, Logging, and Performance Metrics: [HIGH] high

---
> ⚠ Not fact-checked — the grounding judge failed (429); section "Prerequisites & Required Tooling" was not fact-checked (429)

> ⚠ Degraded run — 9 of 9 grounding batches could not be judged (429)

## TL;DR

_TL;DR — compiled from the report's own cited, judged findings_

- To connect LangGraph with the Telegram Bot API for a multi-agent system, a shared LangGraph graph architecture is recommended [2].
- - The main agent calls subagents as tools, decides which one to invoke, supplies the input, and aggregates the results [7].
- State acts as the shared backbone of coordination, where nodes communicate via a mutable state object while preserving immutability for critical context data like `user_id` or `db_conn` [13][36].
- The primary method for securing code execution is the use of isolated containers or virtualized environments. Docker is the standard approach, where untrusted code runs in ephemeral containers that prevent access to the host system [21][28][44][46].

## Prerequisites & Required Tooling

The foundation for a Telegram‑based LangGraph multi‑agent bot hinges on a clear architectural pattern and a curated set of libraries, runtimes, and cloud services.  The pattern is a **StateGraph‑driven workflow** where each competency (probability, math, data engineering, etc.) is represented as a LangGraph node or a LangGraph Swarm agent.  Human‑in‑the‑loop (HITL) interactions are handled by the **TelegramHITL** bridge, while secure code execution is delegated to a **MCP‑based sandbox** or Docker‑isolated runtime.  The core components and tooling are:

| Component | Tool / Repo | Version / Runtime | Key Features | Source |
|-----------|-------------|-------------------|--------------|--------|
| **LangGraph core** | `langgraph` | 0.6.0 (pip) | StateGraph, ToolNode, MemorySaver checkpointer | [53] |
| **Telegram HITL bridge** | `@5dive/langgraph-telegram-hitl` | Node ≥ 18, plain ESM | Streams compiled graph, handles `interrupt()` via Telegram buttons, injectable transport for unit testing | [6] |
| **Multi‑agent orchestration** | `LangGraph Swarm` (via `telegram-agent-mcp-client`) | Python 3.14+, uv, Node + npm | Swarm agents, multimodal & MCP support, native Python tools discovery | [52] |
| **Secure execution sandbox** | `agent-with-sandbox` | Docker (no‑network, read‑only root, non‑root user) | Python script tools (`write_python_file`, `run_python_file`), syntax validation, Black formatting, JSONL tracing | [62] |
| **MCP / One connector** | `@withone/mcp` (One API) | Node + npm | Provides 166 Telegram Bot actions, credentials stored in `ONE_SECRET`, runs via MCP client | [25] |
| **Framework / SDK** | `trpc_agent_sdk` | pip install | Decorators (`@langgraph_llm_node`, `@tool_node`), event conversion, runtime config | [53] |
| **DeepAgents / CianaParrot** | `deepagents` (via `ciana-parrot`) | Docker | Self‑hosted assistant, Telegram integration, sandboxed runtime | [59] |
| **Persistence & observability** | Supabase, DynamoDB, Langfuse | Cloud services | Persistent memory, real‑time features, trace export | [1][62] |
| **Additional utilities** | AssemblyAI STT, Tavily search, OpenRouter | APIs | Speech‑to‑text, web search, LLM tool calling | [1] |
| **Deployment** | Docker Compose (`compose.yaml`), AWS Lambda (optional) | Container runtime | Bot, backend, Selenium services | [52][51] |

### Architectural Pattern
1. **StateGraph Workflow** – Each data‑science competency is a node; the graph is compiled with a `MemorySaver` checkpointer for state persistence.  The compiled graph is fed to `TelegramHITL.run()` to stream execution and present interrupt prompts in Telegram.  This pattern is documented in the `@5dive/langgraph-telegram-hitl` repo.  [6]  
2. **Swarm Agents** – For concurrent, multimodal tasks, the `telegram-agent-mcp-client` repo demonstrates building agents with LangGraph Swarm, automatically discovering native Python tools and MCP servers.  [52]  
3. **Secure Code Execution** – The `agent-with-sandbox` framework provides Docker‑based isolation for Python scripts, with built‑in syntax validation and formatting.  This sandbox can be extended to R by adding an R runtime image, though the repo itself focuses on Python.  [62]  
4. **Telegram API Access** – The One connector (`@withone/mcp`) supplies a set of 166 Telegram Bot actions without embedding credentials in the model context.  Users grant scoped access via the One dashboard, and the MCP client starts the One server alongside the agent.  [25]  
5. **Human‑in‑the‑Loop** – `TelegramHITL` presents Approve/Edit/Respond/Reject buttons for each `interrupt()`, feeding the chosen action back through `Command(resume=…)`.  The transport layer is injectable, enabling unit tests without a live bot.  [6]  

### Required Software & Versions
- **Node.js** ≥ 18 (for `@5dive/langgraph-telegram-hitl`, `@withone/mcp`, Docker Compose)  
- **Python** ≥ 3.10 (recommended 3.14+ for `telegram-agent-mcp-client`)  
- **uv** (Python package manager) – required by `telegram-agent-mcp-client`  
- **Docker** (≥ 20.x) – for sandboxing, Compose, and optional Lambda deployment  
- **pip** – to install `langgraph==0.6.0`, `trpc_agent_sdk`, and other Python deps  
- **npm** – to install Node packages (`@5dive/lang

## Core Architecture: Connecting LangGraph to Telegram

To connect LangGraph with the Telegram Bot API for a multi-agent system, a shared LangGraph graph architecture is recommended. This approach uses a central graph that drives each tenant's agent, with tenant-specific configurations provided via YAML and JSON files [2]. The graph flow follows a simple pattern: START → [Assistant] ⇄ [Tools] → END [2]. This architecture supports long polling and webhooks for Telegram integration [2].

For state management, LangGraph checkpoints are used to maintain conversation state, with options for production persistence like PostgresSaver or RedisSaver [3]. Message aggregation is handled with atomic Redis operations to ensure data integrity [3]. The system employs an async architecture for high concurrency, making it suitable for multi-agent operations [3].

To simplify development, several open-source libraries and SDKs are available. The LangGraph framework itself is a core component, supporting OpenAI and Anthropic LLMs that can be swapped per tenant [2]. Configuration management is handled using Pydantic v2 and PyYAML [2]. For secure code execution, the MCP (Multi-agent Coordination Protocol) framework is recommended, which supports native Python tools and recursive discovery of tools from a specified directory [52]. This setup requires Python 3.14+ and uv for simplified installation [52].

For building Telegram LangGraph agents, the trpc_agent_sdk provides decorators like @langgraph_llm_node and @tool_node to integrate LangGraph nodes and automatically record invocation information [53]. Workflows are built with LangGraph's StateGraph and ToolNode classes, and a requirements-pypi.txt file pins exact dependency versions for reproducible installation [53]. LangGraphAgent requires a compiled LangGraph graph as input and converts LangGraph's streaming output into trpc_agent Event objects [53].

The supervisor pattern is a key component of multi-agent systems, where a central coordinator routes work to specialized agents through conditional edges [37]. This pattern allows for explicit control over agent communication and task handoffs [37]. All agents share a common state that tracks messages and task results, enabling efficient collaboration [37]. Specialized agents each have their own tools and expertise, contributing to the system's modularity and scalability [37].

For complex pipelines such as code generation and data processing, LangGraphAgent is recommended [53]. It uses the LangGraph library version 0.6.0, installable via pip, and requires a compiled LangGraph graph as input [53]. Runtime configuration can be supplied via a RunConfig object, which forwards stream_mode and runnable_config to LangGraph [53]. A LangGraph workflow can be built using LangChain's init_chat_model and LangGraph's StateGraph [53].

In summary, the core architecture for a multi-agent Telegram bot involves a shared LangGraph graph with tenant-specific configurations, async processing, and secure code execution via MCP. Open-source libraries like LangGraph and trpc_agent_sdk simplify development, while the supervisor pattern ensures efficient coordination between specialized agents.

## Designing Competency‑Based Subagents for Data‑Science Domains

The competency‑based subagent pattern in LangGraph is built around a **supervisor‑main agent** that delegates specialized work to isolated child agents.  
- The main agent calls subagents as tools, decides which one to invoke, supplies the input, and aggregates the results [7].  
- Subagents are stateless by default; all conversation memory lives in the supervisor [7].  
- Each subagent has a unique `name` and `description`, a `system_prompt`, a `skills` directory, optional `permissions`, and a `model` [12][14].  
- Skills are loaded from separate directories (e.g., `/skills/probability/`), keeping the subagent’s state fully isolated from the parent [12].  
- The `mode` can be set to `"fork"` to inherit the supervisor’s message history; otherwise it remains `"isolated"` [12].  
- The `create_sub_agent()` helper and the `SubAgent` class simplify construction [14].  

### Domain‑Specific Subagent Templates

| Domain | Suggested Skill Directory | Typical System Prompt | Model Considerations | Key Tools |
|--------|---------------------------|-----------------------|----------------------|-----------|
| Probability & Statistics | `/skills/probability/` | “You are a statistical analyst. Provide rigorous probability calculations, hypothesis tests, and confidence intervals.” | Prefer a model with strong math reasoning (e.g., GPT‑4‑Turbo). | `statsmodels`, `scipy`, `pandas` |
| Mathematics | `/skills/mathematics/` | “You are a mathematician. Solve symbolic equations, perform proofs, and explain concepts.” | Models with symbolic reasoning or integration of external CAS tools. | `sympy`, `wolframalpha` |
| Data Engineering | `/skills/data_engineering/` | “You are a data engineer. Design ETL pipelines, optimize queries, and manage data schemas.” | Models that can generate code snippets and SQL. | `sqlalchemy`, `pandas`, `dbt` |
| Databases/BI | `/skills/databases_bi/` | “You are a BI specialist. Generate dashboards, write complex SQL, and explain data lineage.” | Models that can output SQL and visualization code. | `dbt`, `looker`, `metabase` |
| Time‑Series Forecasting | `/skills/time_series/` | “You are a time‑series expert. Build forecasting models, evaluate metrics, and recommend techniques.” | Models that can produce code for `prophet`, `statsforecast`. | `prophet`, `statsforecast`, `pmdarima` |
| Data Visualization | `/skills/visualization/` | “You are a data viz expert. Create clear, insightful plots and recommend chart types.” | Models that output `matplotlib`, `seaborn`, `plotly` code. | `matplotlib`, `plotly` |
| Machine Learning / AI | `/skills/machine_learning/` | “You are an ML engineer. Train models, tune hyperparameters, and explain results.” | Models that can generate `scikit‑learn`, `tensorflow`, `pytorch` code. | `scikit‑learn`, `tensorflow`, `pytorch` |
| Python | `/skills/python/` | “You are a Python developer. Write clean, idiomatic Python code and explain best practices.” | Any LLM capable of code generation. | `black`, `pylint` |
| R | `/skills/r/` | “You are an R programmer. Write tidyverse code, perform statistical tests, and plot with ggplot2.” | Models that can output R syntax

## State Management, Context Sharing, and Message Routing

In LangGraph-driven Telegram bots, state management, context sharing, and message routing must adhere to a structured approach to ensure consistency, scalability, and reliability across specialized subagents. **State acts as the shared backbone** of coordination, where nodes communicate via a mutable state object while preserving immutability for critical context data like `user_id` or `db_conn` [13][36]. Each node’s signature follows `State -> Partial`, meaning updates are partial and non-destructive, with explicit reducers controlling update semantics—default behavior overwrites values, while custom reducers (e.g., `add_messages`) enable accumulation or conflict resolution [13][35][36][11].

For **context preservation**, LangGraph distinguishes between short-term (thread-scoped) and long-term (durable) memory. Thread-level persistence—critical for multi-turn conversations—relies on `thread_id`, ideally mapped to Telegram’s `chat_id` for isolation [5][33]. In production, this requires a checkpointer (e.g., PostgreSQL, Redis, or MongoDB) to persist state across sessions, with a one-time `setup()` call for databases like Redis [5][33]. State schemas should be designed as explicit contracts using `TypedDict`, Pydantic models, or dataclasses, avoiding monolithic objects and ensuring meaningful field names to clarify ownership [35][11]. **Message history** is managed via the `add_messages` reducer, which merges lists while preserving message IDs and handling updates or removals atomically [35][36][11].

Message routing leverages LangGraph’s **parallel fan-out** via `Send` or sequential `Command` for specialized subagents, with routing logic decoupled from stateful agents [20]. For human-in-the-loop (HITL) workflows, `interrupt()` pauses execution to solicit user input when errors (e.g., missing data) require intervention [4][33]. **Parallelism** is enabled for subagents handling independent tasks (e.g., parallel statistical analysis and data visualization), but conflicts on non-reducer keys raise `InvalidUpdateError` to prevent race conditions [36][11]. To mitigate transient errors (e.g., API rate limits), retry policies can be embedded in state, while LLM-recoverable errors (e.g., parsing failures) loop back with the error stored for context [4].

For **scalability**, state channels map keys to types (e.g., lists, dicts), and reducers must handle merges explicitly [36]. Private state can be shared between nodes without polluting the global schema, though this requires careful design to avoid leaks [11]. Testing must validate **state transitions**, not just outputs, to catch intermediate inconsistencies [35]. In Telegram-specific workflows, the `MessagesState` class extends conversation history, while `Overwrite` bypasses reducers for resets or replacements [11][5]. Persistence layers (e.g., Redis) ensure atomic operations for message aggregation, aligning with LangGraph’s async architecture for high concurrency [5][3]. **Key practices**:
- Use reducers for lists/dicts and test reducer logic independently [36][11].
- Isolate user contexts via `thread_id` and validate schemas for input/output [5][11].
- Design state as a contract with explicit ownership and meaningful names [35].
- Handle errors gracefully with retries, LLM recovery, or HITL interrupts [4][33].

## Secure Sandboxed Execution of Python and R Code

To ensure secure execution of user-provided Python and R scripts within a LangGraph multi-agent architecture, developers should implement isolated execution environments that enforce strict resource constraints and security boundaries.

### Isolation Mechanisms
The primary method for securing code execution is the use of isolated containers or virtualized environments. Docker is the standard approach, where untrusted code runs in ephemeral containers that prevent access to the host system [21][28][44][46]. For enhanced security, developers may utilize:
* **MicroVMs:** Firecracker microVMs or Podflare Pods provide kernel-level isolation, offering stronger security than standard containers [42][45].
* **WebAssembly (WASM):** Using Pyodide or WASM runtimes allows for in-process sandboxing, where code executes with no inherent access to files, networks, or dependencies unless explicitly granted by the host [48][49].
* **Kernel-level Hardening:** Tools like `nsjail` utilize Linux namespaces and Seccomp-bpf policies to block dangerous syscalls (e.g., `ptrace`, `mount`) and restrict filesystem access [50]. Optional gVisor integration is highly recommended for enhanced kernel-level protection [26].

### Resource and Security Constraints
To prevent resource exhaustion and malicious activity, sandboxes must enforce the following limits:
* **Execution Time:** Timeouts are critical to prevent infinite loops. Standard limits range from 3 to 60 seconds [21][26][28][29][46].
* **Resource Quotas:** Enforce strict limits on memory (e.g., 256 MB to 512 MB), CPU usage, and process counts (e.g., PID limits) to mitigate memory abuse and fork bombs [26][28][41][46][50].
* **Filesystem Security:** Filesystems should be read-only, preventing writes to host directories [28][46]. If file interaction is required, use explicit import/export mechanisms or `tmpfs` directories [41][50].
* **Network Isolation:** Disable network access by default to prevent data exfiltration and unauthorized connections to internal services [28][29][46].
* **Identity Management:** Run containers as non-root users (e.g., UID 65532) to minimize the impact of potential escapes [41][44][24].

### Lifecycle and State Management
Ephemeral environments are the safest choice, where containers are destroyed immediately after execution to ensure no data persists [26][28][47]. However, for workflows requiring state across multiple turns, developers can:
* **Persist State:** Use dedicated sandbox containers per conversation that maintain variables and imports, while ensuring they are automatically cleaned up after a period of inactivity (e.g., 10 minutes) [29][42][45][49].
* **Snapshotting:** Implement snapshot-based forking to preserve Python state for parallel hypothesis testing [45].
* **Cleanup Middleware:** Utilize middleware to trigger container removal upon thread deletion or session termination [29][41][46].

### Audit and Monitoring
Security is bolstered by logging execution metadata, such as request IDs, status, and resource utilization (CPU/memory), in formats like JSON for audit purposes [43][50]. Automated penetration testing, including suites probing shell injection and path traversal, should be integrated into the development pipeline to verify the robustness of the sandbox configuration [50].

## Monitoring, Logging, and Performance Metrics

To assess reliability and performance of the multi-agent bot in production, use the following monitoring, logging, and evaluation metrics:

- **Latency Metrics**: Track end-to-end latency percentiles and per-agent latency decomposition to identify bottlenecks [22]. For example, if end-to-end P95 latency is 8 seconds and the product search agent's P95 latency is 6 seconds, focus optimization on the product search agent [22].
- **Token Usage**: Monitor input and output tokens separately by agent and model to track operational costs [22]. Use token-overlap scores to measure context handoff efficiency between agents [27].
- **Error Rates**: Track error rates by type and per-agent error rates to trigger alerts when any single agent's error rate exceeds 5% in a 5-minute window [22].
- **Escalation Rates**: Measure how often the automated multi-agent system hands off to human support, with low escalation rates indicating strong agent capability [22].
- **Agent Health Metrics**: Monitor heartbeat timestamps, context window utilization, and tool call error counters to assess agent health [30].
- **Task Performance Metrics**: Track completion status counters, duration histograms, and queue depth gauges to monitor task performance [30].
- **Quality Signal Metrics**: Monitor git commits, reverts, content published, security findings, test pass ratio, and code review approval ratio to assess quality [30].
- **User Feedback**: Collect explicit ratings or comments from users to evaluate performance [38].
- **Automated Evaluation Metrics**: Use LLMs to score outputs and set up automated evaluations [38].
- **Online Evaluation**: Monitor real user interactions and analyze outcomes continuously, sampling 10-20% of production traffic for cost-efficiency [31][38].
- **Annotation Queues**: Route specific traces for review, such as runs with negative feedback, high-cost interactions, or queries from a specific time window [31].

Use OpenTelemetry for industry-standard telemetry, instrument agent code to emit traces and metrics, and combine multiple metrics for comprehensive coverage [38]. Implement dynamic thresholds for alerts on latency degradation, per-agent error rates, escalation spikes, and token usage anomalies [22]. Use MLflow to capture traces and aggregate them into navigable Directed Acyclic Graphs (DAGs) for multi-agent frameworks [27]. Prometheus and Grafana can be used to monitor agent fleets by scraping metrics from agent pods every 15 seconds and rendering dashboards [30]. Azure Monitor workbooks aggregate OpenTelemetry telemetry from all agents into interactive dashboards, providing a unified view of multi-agent system health, cost trends, and error patterns [22].

## Uncited specifics

_Sentences that state a number, an amount or a date without a citation. A heuristic scan: the body is not marked, and a figure here may be common knowledge._

- **Telegram API Access** – The One connector (`@withone/mcp`) supplies a set of 166 Telegram Bot actions without embedding credentials in the model context.
- **Node.js** ≥ 18 (for `@5dive/langgraph-telegram-hitl`, `@withone/mcp`, Docker Compose)
- **Python** ≥ 3.10 (recommended 3.14+ for `telegram-agent-mcp-client`)
- **Docker** (≥ 20.x) – for sandboxing, Compose, and optional Lambda deployment
- **pip** – to install `langgraph==0.6.0`, `trpc_agent_sdk`, and other Python deps
- **npm** – to install Node packages (`@5dive/lang

## Sources

1. [ginzlabs/tg-ai-agent](https://github.com/ginzlabs/tg-ai-agent)
2. [yerdaulet-damir/langgraph-sales-agent](https://github.com/yerdaulet-damir/langgraph-sales-agent)
3. [francescofano/langgraph-telegram-bot](https://github.com/francescofano/langgraph-telegram-bot)
4. [Thinking in LangGraph - Docs by LangChain](https://docs.langchain.com/oss/python/langgraph/thinking-in-langgraph)
5. [Memory - Docs by LangChain](https://docs.langchain.com/oss/python/langgraph/add-memory)
6. [5dive-ai/langgraph-telegram-hitl](https://github.com/5dive-ai/langgraph-telegram-hitl)
7. [Subagents - Docs by LangChain](https://docs.langchain.com/oss/python/langchain/multi-agent/subagents)
11. [Use the graph API - Docs by LangChain](https://docs.langchain.com/oss/python/langgraph/use-graph-api)
12. [Subagents - Docs by LangChain](https://docs.langchain.com/oss/python/deepagents/subagents)
13. [StateGraph](https://reference.langchain.com/python/langgraph/graph/StateGraph)
14. [Subagents](https://reference.langchain.com/python/deepagents/subagents)
20. [Router - Docs by LangChain](https://docs.langchain.com/oss/python/langchain/multi-agent/router)
21. [onyx-dot-app/python-sandbox](https://github.com/onyx-dot-app/python-sandbox/)
22. [learn-pr/wwl-data-ai/aaai-implement-distributed-observability-multi-agent-opentelemetry/in](https://github.com/MicrosoftDocs/learn/blob/main/learn-pr/wwl-data-ai/aaai-implement-distributed-observability-multi-agent-opentelemetry/includes/4-configure-telemetry-aggregation-dashboards.md)
24. [lemenkov/mcp-sandbox](https://github.com/lemenkov/mcp-sandbox)
25. [How to connect LangGraph to Telegram Bot](https://www.withone.ai/connect/langgraph/telegram-bot)
26. [SINTEF/pybox](https://github.com/SINTEF/pybox)
27. [AI observability for production: Seeing Inside Your Multi-Agent System with MLflow | MLflo](https://mlflow.org/blog/observability-multi-agent-part-1/)
28. [Python Sandbox | Synapse AI](https://docs.synapseorch.com/tools/sandbox)
29. [Code Sandboxing – TeamWeb AI](https://docs.teamweb.ai/docs/security/sandboxing/)
30. [Building an Agent Observability Stack with Prometheus and Grafana | Agent.ceo Blog](https://agent.ceo/blog/agent-observability-prometheus-cyborgenic)
31. [How to Monitor AI Agents in Production](https://www.langchain.com/blog/production-monitoring)
33. [Building Human-in-the-Loop AI Workflows with LangGraph and Persistent State | by Ruslan Al](https://medium.com/@ruslan.alekseyev/building-human-in-the-loop-ai-workflows-with-langgraph-and-persistent-state-79698bf7ba1d)
35. [6 Powerful State Management in LangGraph Patterns](https://www.skakarh.com/blog/state-management-in-langgraph)
36. [State Management - LangGraph](https://www.mintlify.com/langchain-ai/langgraph/concepts/state)
37. [Multi-Agent Coordination - LangGraph](https://www.mintlify.com/langchain-ai/langgraph/tutorials/multi-agent)
38. [AI Agents in Production: Observability & Evaluation](https://microsoft.github.io/ai-agents-for-beginners/10-ai-agents-production/)
41. [eduresser/sandbox-agent](https://github.com/eduresser/sandbox-agent)
42. [LangGraph code execution tool in a sandbox · Runtime](https://withruntime.com/integrations/langgraph)
43. [hunyuansandbox/multi-language-sandbox - Docker Image](https://hub.docker.com/r/hunyuansandbox/multi-language-sandbox)
44. [josefdc/write-a-better-codeAgent](https://github.com/josefdc/write-a-better-codeAgent)
45. [Adding a secure code-execution tool to LangChain agents with Podflare — Podflare](https://podflare.ai/blog/langchain-code-execution-tool-with-sandbox)
46. [wankhede04/mcp-powered-ai-assistance](https://github.com/wankhede04/mcp-powered-ai-assistance)
47. [DeployApps | Run Python code for AI data analysis with LangGraph](https://deployapps.dev/blog/data-analyst-agent-langgraph-genezio/)
48. [How Deep Agents Run Untrusted Code Without a Sandbox](https://www.langchain.com/blog/running-untrusted-agent-code-without-a-sandbox)
49. [langchain-sandbox v0.0.6](https://pypi.org/project/langchain-sandbox/)
50. [nithitsuki/goboxd](https://github.com/nithitsuki/goboxd)
51. [dor-rondel/telegram-data-agent](https://github.com/dor-rondel/telegram-data-agent)
52. [philogicae/telegram-agent-mcp-client](https://github.com/philogicae/telegram-agent-mcp-client/)
53. [docs/mkdocs/en/langgraph_agent.md](https://github.com/trpc-group/trpc-agent-python/blob/HEAD/docs/mkdocs/en/langgraph_agent.md)
59. [emanueleielo/ciana-parrot](https://github.com/emanueleielo/ciana-parrot)
62. [evylegzhanin/agent-with-sandbox](https://github.com/evylegzhanin/agent-with-sandbox)

## Degradation notes

- [r1] skip: research.digest https://hub.docker.com/r/hunyuansandbox/multi-language-sandbox#chunk1 (role research.digest: every engine failed after 3 attempts (last: DriverError: provider freellmapi: error in the response body: Upstream error from Nvidia: ResourceExhausted: Worker local total request limit reached (2456/16)))
- [r1] skip: compose.findings_extract Secure Sandboxed Execution of Python and R Code (role compose.findings_extract: every engine failed after 5 attempts (last: unparseable: ValueError: no useful JSON object found in: 'We need to extract factual findings from ONE section of the research report. The section is "Secure Sandboxed Execution of Python and R Code". We need to produce JSON with array of findings. Each find' (required >= 1 keys, any of ('findings',))
- [r1] skip: panel.grounding batch 6 (role panel.grounding: every engine failed after 3 attempts (last: DriverError: provider freellmapi: error in the response body: Upstream error from Nvidia: ResourceExhausted: Worker local total request limit reached (387/16)))
- [r1] skip: compose.findings_extract Analysis (role compose.findings_extract: every engine failed after 4 attempts (last: unparseable: ValueError: no useful JSON object found in: '{\n  "findings": [\n    {\n      "claim": "A shared LangGraph graph can be connected to Telegram via the @5dive/langgraph-telegram-hitl package using a bot token and chatId.",\n      "sentence": "A single' (required >= 1 keys, any of ('findin))
- [r1] skip: research.digest https://github.com/Mubder/kazma#chunk2 (role research.digest: every engine failed after 3 attempts (last: RateLimitError: Error code: 429 - {'error': {'message': 'All models exhausted. Add more API keys or wait for rate limits to reset.', 'type': 'routing_error'}}))
- [r1] skip: research.digest https://forum.langchain.com/t/how-to-build-a-custom-subagent-which-by-itself-a-langgraph-graph-which-have-its-own-schema/3002/4 (role research.digest: every engine failed after 3 attempts (last: RateLimitError: Error code: 429 - {'error': {'message': 'All models exhausted. Add more API keys or wait for rate limits to reset.', 'type': 'routing_error'}}))
- [r1] degrade: outline.plan → one_section_per_subquestion_roundrobin_notes (role outline.plan: every engine failed after 3 attempts (last: RateLimitError: Error code: 429 - {'error': {'message': 'All models exhausted. Add more API keys or wait for rate limits to reset.', 'type': 'routing_error'}}))
- [r1] skip: compose.section Core Architecture: Connecting LangGraph to Telegram (role compose.section: every engine failed after 3 attempts (last: RateLimitError: Error code: 429 - {'error': {'message': 'All models exhausted. Add more API keys or wait for rate limits to reset.', 'type': 'routing_error'}}))
- [r1] skip: compose.section Designing Competency‑Based Subagents for Data‑Science Domains (role compose.section: every engine failed after 3 attempts (last: RateLimitError: Error code: 429 - {'error': {'message': 'All models exhausted. Add more API keys or wait for rate limits to reset.', 'type': 'routing_error'}}))
- [r1] skip: compose.findings_extract Prerequisites & Required Tooling (role compose.findings_extract: every engine failed after 3 attempts (last: RateLimitError: Error code: 429 - {'error': {'message': 'All models exhausted. Add more API keys or wait for rate limits to reset.', 'type': 'routing_error'}}))
- [r1] skip: compose.findings_extract Analysis (role compose.findings_extract: every engine failed after 3 attempts (last: RateLimitError: Error code: 429 - {'error': {'message': 'All models exhausted. Add more API keys or wait for rate limits to reset.', 'type': 'routing_error'}}))
- [r1] skip: panel.grounding batch 1 (role panel.grounding: every engine failed after 3 attempts (last: RateLimitError: Error code: 429 - {'error': {'message': 'All models exhausted. Add more API keys or wait for rate limits to reset.', 'type': 'routing_error'}}))
- [r1] skip: panel.grounding batch 2 (role panel.grounding: every engine failed after 3 attempts (last: RateLimitError: Error code: 429 - {'error': {'message': 'All models exhausted. Add more API keys or wait for rate limits to reset.', 'type': 'routing_error'}}))
- [r1] skip: panel.grounding batch 3 (role panel.grounding: every engine failed after 3 attempts (last: RateLimitError: Error code: 429 - {'error': {'message': 'All models exhausted. Add more API keys or wait for rate limits to reset.', 'type': 'routing_error'}}))
- [r1] skip: panel.grounding batch 5 (role panel.grounding: every engine failed after 3 attempts (last: RateLimitError: Error code: 429 - {'error': {'message': 'All models rate-limited. Last error: OpenRouter API error 404: This model is unavailable for free. The paid version is available now - use this slug instead: nvidia/nemotron-3-nano-30b-a3b', 'type': 'rate_limit_error'}}))
- [r1] skip: panel.grounding batch 6 (role panel.grounding: every engine failed after 3 attempts (last: InternalServerError: Error code: 502 - {'error': {'message': 'Provider error (Mistral Large 3): Mistral API error 403: Forbidden', 'type': 'provider_error'}}))
- [r1] skip: panel.grounding batch 7 (role panel.grounding: every engine failed after 3 attempts (last: RateLimitError: Error code: 429 - {'error': {'message': 'All models exhausted. Add more API keys or wait for rate limits to reset.', 'type': 'routing_error'}}))
- [r1] skip: panel.grounding batch 8 (role panel.grounding: every engine failed after 3 attempts (last: RateLimitError: Error code: 429 - {'error': {'message': 'All models exhausted. Add more API keys or wait for rate limits to reset.', 'type': 'routing_error'}}))
- [r1] skip: panel.grounding batch 9 (role panel.grounding: every engine failed after 3 attempts (last: RateLimitError: Error code: 429 - {'error': {'message': 'All models rate-limited. Last error: OpenRouter API error 429: Rate limit exceeded: free-models-per-day. Add 10 credits to unlock 1000 free model requests per day', 'type': 'rate_limit_error'}}))
- [r1] skip: compose.section Prerequisites & Required Tooling (role compose.section: every engine failed after 3 attempts (last: RateLimitError: Error code: 429 - {'error': {'message': 'All models exhausted. Add more API keys or wait for rate limits to reset.', 'type': 'routing_error'}}))
- [r1] skip: compose.section Core Architecture: Connecting LangGraph to Telegram (role compose.section: every engine failed after 3 attempts (last: RateLimitError: Error code: 429 - {'error': {'message': 'All models exhausted. Add more API keys or wait for rate limits to reset.', 'type': 'routing_error'}}))
- [r1] skip: compose.section Designing Competency‑Based Subagents for Data‑Science Domains (role compose.section: every engine failed after 3 attempts (last: RateLimitError: Error code: 429 - {'error': {'message': 'All models exhausted. Add more API keys or wait for rate limits to reset.', 'type': 'routing_error'}}))
- [r1] skip: compose.section State Management, Context Sharing, and Message Routing (role compose.section: every engine failed after 3 attempts (last: RateLimitError: Error code: 429 - {'error': {'message': 'All models exhausted. Add more API keys or wait for rate limits to reset.', 'type': 'routing_error'}}))
- [r1] skip: compose.section Secure Sandboxed Execution of Python and R Code (role compose.section: every engine failed after 3 attempts (last: RateLimitError: Error code: 429 - {'error': {'message': 'All models exhausted. Add more API keys or wait for rate limits to reset.', 'type': 'routing_error'}}))
- [r1] skip: compose.findings_extract Prerequisites & Required Tooling (role compose.findings_extract: every engine failed after 3 attempts (last: RateLimitError: Error code: 429 - {'error': {'message': 'All models exhausted. Add more API keys or wait for rate limits to reset.', 'type': 'routing_error'}}))
- [r1] degrade: compose.analyst → omit_analysis (role compose.analyst: every engine failed after 3 attempts (last: RateLimitError: Error code: 429 - {'error': {'message': 'All models exhausted. Add more API keys or wait for rate limits to reset.', 'type': 'routing_error'}}))
- [r1] skip: panel.grounding batch 1 (role panel.grounding: every engine failed after 3 attempts (last: RateLimitError: Error code: 429 - {'error': {'message': 'All models exhausted. Add more API keys or wait for rate limits to reset.', 'type': 'routing_error'}}))
- [r1] skip: panel.grounding batch 2 (role panel.grounding: every engine failed after 3 attempts (last: RateLimitError: Error code: 429 - {'error': {'message': 'All models exhausted. Add more API keys or wait for rate limits to reset.', 'type': 'routing_error'}}))
- [r1] skip: panel.grounding batch 3 (role panel.grounding: every engine failed after 3 attempts (last: RateLimitError: Error code: 429 - {'error': {'message': 'All models exhausted. Add more API keys or wait for rate limits to reset.', 'type': 'routing_error'}}))
- [r1] skip: panel.grounding batch 4 (role panel.grounding: every engine failed after 3 attempts (last: RateLimitError: Error code: 429 - {'error': {'message': 'All models exhausted. Add more API keys or wait for rate limits to reset.', 'type': 'routing_error'}}))
- [r1] skip: panel.grounding batch 5 (role panel.grounding: every engine failed after 3 attempts (last: RateLimitError: Error code: 429 - {'error': {'message': 'All models exhausted. Add more API keys or wait for rate limits to reset.', 'type': 'routing_error'}}))
- [r1] skip: panel.grounding batch 6 (role panel.grounding: every engine failed after 3 attempts (last: RateLimitError: Error code: 429 - {'error': {'message': 'All models exhausted. Add more API keys or wait for rate limits to reset.', 'type': 'routing_error'}}))
- [r1] skip: panel.grounding batch 7 (role panel.grounding: every engine failed after 3 attempts (last: RateLimitError: Error code: 429 - {'error': {'message': 'All models exhausted. Add more API keys or wait for rate limits to reset.', 'type': 'routing_error'}}))
- [r1] skip: panel.grounding batch 8 (role panel.grounding: every engine failed after 3 attempts (last: RateLimitError: Error code: 429 - {'error': {'message': 'All models exhausted. Add more API keys or wait for rate limits to reset.', 'type': 'routing_error'}}))
- [r1] skip: panel.grounding batch 9 (role panel.grounding: every engine failed after 3 attempts (last: RateLimitError: Error code: 429 - {'error': {'message': 'All models exhausted. Add more API keys or wait for rate limits to reset.', 'type': 'routing_error'}}))
- [r1] skip: panel.coverage report (role panel.coverage: every engine failed after 3 attempts (last: RateLimitError: Error code: 429 - {'error': {'message': 'All models exhausted. Add more API keys or wait for rate limits to reset.', 'type': 'routing_error'}}))

---

_Generated by Argus • 2026-10-25T23:26:37.108793+04:00 • mode: Long_
