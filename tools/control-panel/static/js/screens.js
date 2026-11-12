/* screens.js: the navigation model (rail sections), which inventory areas each Configure screen shows, and the "why" line of
   every setting group. Group names come from registry/settings_inventory.json; a group without an entry here gets a generated
   summary line, never an invented claim. */

export const NAV = [
  { section: "Operate", items: [["overview", "Overview", "layout-grid"], ["services", "Services", "server"], ["logs", "Logs", "terminal"], ["activity", "Activity", "activity"]] },
  { section: "Configure", items: [["telegram", "Telegram bot", "message-square"], ["engines", "Models & engines", "cpu"], ["knowledge", "Knowledge", "brain"],
    ["money", "Money & policy", "gauge"], ["privacy", "Data & privacy", "shield-check"], ["paths", "Paths & storage", "hard-drive"]] },
  { section: "Build", items: [["deliverables", "Deliverables", "files"], ["roadmap", "Roadmap", "route"]] },
  { section: "Panel", items: [["staged", "Staged changes", "git-compare"], ["presets", "Presets", "bookmark"], ["settings", "All settings", "list-filter"], ["appearance", "Appearance", "palette"]] },
];

export const SCREEN_TITLE = Object.fromEntries(NAV.flatMap((n) => n.items.map(([id, t]) => [id, t])));

export const AREA_TITLES = {
  telegram: "Telegram bot", intake: "Intake and tiers", questions: "Question cards", gates: "Gates and approval", models: "Models and engines",
  knowledge: "Knowledge", money: "Money and caps", data_policy: "Data policy", security: "Security", sandbox: "Sandbox", storage: "Storage",
  observability: "Observability", panel: "Panel runtime",
};

/* area -> the screen that owns it (palette jumps and "where is this setting" links) */
export const AREA_SCREEN = {
  telegram: "telegram", intake: "telegram", questions: "telegram", gates: "telegram", models: "engines", knowledge: "knowledge", money: "money",
  data_policy: "privacy", security: "privacy", sandbox: "privacy", storage: "paths", observability: "paths", panel: "appearance",
};

export const CHANGED_BY = {
  code: "a code change in the repo", env: "an environment variable in .env, then recreate the container", "engines json": "ds_agents_engines.json",
  "compose.yaml": "compose.yaml, then recreate the container", "db setting": "a database settings row", planned: "no mechanism exists yet",
};

export const GROUP_WHY = {
  "telegram/Connection": "How the bot reaches Telegram and who it talks to. Today that is one owner, private chats only, long polling; timeouts below tune the polling loop.",
  "telegram/Messages and formatting": "How replies are shaped for a phone screen: length limits, link previews, formatting, button payloads and result files.",
  "telegram/Progress and cards": "The live progress card of a run: how long it can be edited, how many steps it shows and which buttons the result card carries.",
  "telegram/Notifications": "What the bot tells the owner unprompted: health notices, back-online messages, quiet hours and budget alerts.",
  "telegram/Rate limits and retries": "How the bot stays inside Telegram's limits: rate-limit handling, retry backoff and the outbox that sends messages at most once.",
  "telegram/Files and inbox": "What the owner may upload, where it lands on disk and how it joins a project. Files over 20 MB go through the drop folder and /inbox.",
  "telegram/Mini App and extras": "The menu button, the Mini App auth key, voice notes, per-project topics and the command menu. Most of this ships with M7 to M9.",
  "intake/Tier selection": "Which tier a plain message starts at and the highest tier that may run on its own.",
  "intake/Rules fallback": "The keyword and risk rules that classify a message when the model classifier is unavailable.",
  "intake/Estimates": "Cost estimates shown for classification and for a quick answer.",
  "intake/Defaults": "The project a chat run belongs to when none is named.",
  "intake/Forced tiers": "Slash commands that skip classification and force a tier.",
  "intake/Models": "The engine used to classify a message.",
  "questions/Timeouts": "How long a question card waits for the owner before its default applies.",
  "questions/Cards": "How question cards look and how the owner can answer them.",
  "questions/Behaviour": "What a pending question blocks, and the tool an agent uses to ask.",
  "gates/Auto-approval": "What may be approved without the owner: the USD ceiling, the highest level and what is never automatic.",
  "gates/Degradation": "When the bot shows a degradation banner instead of failing silently.",
  "gates/Timeouts": "How long a destructive confirmation stays valid.",
  "gates/Gate kinds": "The kinds of approval gate a run can raise.",
  "gates/Behaviour": "How gate cards behave: stale-card protection, buttons, edit-by-reply, the plan gate policy and the pre-registration lock.",
  "money/Account caps": "Hard daily and monthly spend limits across everything the team does.",
  "money/Per-run caps by tier": "What one run may use at each tier, per resource. T0 is a quick answer, T3 is a long project.",
  "money/Behaviour": "How budgets are enforced: reservation before spend, token and context limits, digest threshold and quota waits.",
  "data_policy/Policy levels": "The levels a project can be set to, from cloud-allowed to local-only.",
  "data_policy/Defaults": "The level new projects and chat start with, and whether anything is kept.",
  "data_policy/Enforcement": "How the level is enforced: which engines are allowed for local-only, what is filtered or redacted before a prompt leaves.",
  "models/Active profile": "Which engines profile the orchestrator reads at start. Switching it is a safe action on this screen's top half.",
  "models/Config layers": "Where the engines configuration is read from and how layers combine.",
  "models/Profile bindings": "Which provider and model each tier and role uses, per profile.",
  "models/Price table": "Per-token prices used to cost calls and enforce budgets.",
  "models/Call behaviour": "Retries, quota handling and truncation for every model call.",
  "models/Roles": "The roles that models are bound to.",
  "models/Probes": "How long the panel and the doctor wait when probing a provider.",
  "knowledge/Noetrix vault": "The owner's vault: address, token variable name, timeouts, grounding and hybrid search settings.",
  "knowledge/ARGUS research": "The cited web-research bot: address, link token variable name, concurrency and relay mode.",
  "knowledge/Light web": "Plain web search and fetch used when a full ARGUS run is not warranted.",
  "knowledge/Providers on the host": "Model providers that run on the host rather than in a container.",
  "sandbox/sandboxd": "The only service that talks to Docker for kernels.",
  "sandbox/Kernel profiles": "Kernel sizes and images.",
  "sandbox/Admission": "How much memory kernels may use at once.",
  "sandbox/Egress": "Whether kernels have any network access, and how much data may leave.",
  "sandbox/Execution": "Output cut-offs and per-run sandbox time and slot limits.",
  "sandbox/Disk limits": "How much disk one project's /work may use, and how much of the Docker disk must stay free.",
  "sandbox/T1 path (M4b)": "Waiting, polling and result-size settings of quick data tasks (T1). Stored in the database.",
  "storage/Paths": "Where the stack keeps its files on the host and inside containers.",
  "storage/Volumes": "Docker volumes that hold artifacts and the database.",
  "storage/Postgres": "Database port, image, roles and connection behaviour.",
  "storage/Safeguards": "Protections against cloud-sync folders and file name conflicts.",
  "storage/Events": "How much event data may be kept inline.",
  "storage/Backups": "Nightly backup and the planned S3 store.",
  "observability/Logging": "Log format and level of the services.",
  "observability/Heartbeats": "How services report that they are alive and which ones are expected.",
  "observability/Doctor": "The checks run by dsa doctor.",
  "observability/Events": "The JSONL mirror of run events.",
  "observability/Tracing": "Optional tracing and metrics exporters.",
  "security/Containers": "Hardening applied to every service container.",
  "security/Secrets": "Which service holds which secret. Names only; values live in .env.",
  "security/Side-effect levels": "How tools are classified by what they can change.",
  "security/Agent tool profiles": "Which tools each agent role may hold.",
  "security/Prompt safety": "Patterns used to catch prompt injection.",
  "security/External writes": "How external writes are leased so they happen at most once.",
  "security/Run engine": "Polling, command pump and stop behaviour of the orchestrator, and who may decide.",
  "panel/Docker reach": "Which containers this panel is allowed to restart.",
  "panel/Paths": "The files the panel reads and writes.",
  "panel/History": "The status history the panel samples and the audit log of its own actions.",
};

export function groupWhy(area, group, items) {
  const k = `${area}/${group}`;
  if (GROUP_WHY[k]) return GROUP_WHY[k];
  const m = /^Provider: (.+)$/.exec(group);
  if (m) return `Connection, key variable names and call settings of the ${m[1]} provider. Keys are shown by variable name only.`;
  return `${items.length} setting${items.length === 1 ? "" : "s"} in this group.`;
}
