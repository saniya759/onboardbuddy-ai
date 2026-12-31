# OnboardBuddy AI — New Intern & Employee Onboarding Agent

A full-stack, multi-tenant **Tool-Calling AI Agent** built with **Python + FastAPI + MongoDB (with SQLite fallback) + Google Gemini / OpenAI + HTML/CSS/JavaScript**.

It acts as a smart onboarding buddy for newly joined interns and employees:
- Serves a role-based **Day-1 to Week-2 checklist** (`backend`, `frontend`, `data`, `general`)
- Answers **company handbook & policy FAQs** (office timings, WFH, leaves, stipend, VPN, Git/PR rules)
- Creates and tracks real **IT access tickets** in SQLite (with duplicate-ticket protection + Gmail SMTP notifications)
- Schedules **1-on-1 check-in meetings** (with `.ics` calendar invite emails & optional Google Calendar API) and submits **leave requests**
- Updates onboarding **task completion progress** from chat or interactive checkboxes
- Generates live **Manager Progress Summaries** and displays every **Agent Tool Call Trace** in the UI

---

## Screenshots

### Login (HR & Intern Roles)
![OnboardBuddy AI Login](docs/screenshots/login.jpg)

### HR Command Dashboard
![HR Command Dashboard](docs/screenshots/hr-dashboard.jpg)

### AI Chat Assistant (with Agent Tool Trace)
![AI Chat Assistant](docs/screenshots/ai-chat.png)

---

## Folder Structure

```text
Agent/
├── backend/
│   ├── __init__.py
│   ├── main.py                  # FastAPI routes, APIs & static frontend hosting
│   ├── agent.py                 # ReAct Tool-Calling loop (Gemini / OpenAI / Local fallback)
│   ├── tools.py                 # Agent tools, JSON schemas & FAQ logic
│   ├── constants.py             # Default org constants & role checklist templates
│   ├── database.py              # Unified DB layer (MongoDB default + SQLite fallback)
│   ├── mongo_db.py              # Multi-tenant MongoDB layer (13+ collections)
│   ├── auth.py                  # PBKDF2 hashing, JWT tokens & RBAC guards
│   ├── crypto_utils.py          # Fernet encryption for integration secrets
│   ├── rag_service.py           # Company handbook upload (.pdf/.docx/.txt/.md) & RAG search
│   ├── analytics_service.py     # HR Dashboard KPIs & ROI analytics
│   ├── integrations_service.py  # Encrypted per-company integration configs
│   ├── notifications.py         # Gmail SMTP email & .ics attachment sender
│   ├── calendar_service.py      # .ics invite builder & Google Calendar API
│   ├── slack_service.py         # Slack Web API alerts (chat.postMessage)
│   ├── teams_service.py         # Microsoft Teams Workflows Webhook (Adaptive Cards)
│   ├── github_service.py        # GitHub REST API (org invites & repo issues)
│   ├── bot_service.py           # Role-aware Slack bot router (Intern AI / HR commands)
│   └── mcp_server.py            # MCP SDK v2 Server (stdio & Streamable HTTP)
├── frontend/
│   ├── login.html               # Role-based Login & Signup page
│   ├── index.html               # AI Chat Assistant + Agent Tool Trace
│   ├── checklist.html           # Day-1 to Week-2 Checklist + Progress Bar
│   ├── tickets.html             # IT Access Tickets + Raise/Approve Actions
│   ├── summary.html             # Progress Summary, 1-on-1 Meetings & Leaves
│   ├── interns.html             # Manage & Onboard New Interns
│   ├── hr.html                  # HR Command Dashboard & KPIs
│   ├── knowledge.html           # Company Handbook (RAG) & Role Templates
│   ├── integrations.html        # GitHub, Slack, MS Teams & Gmail SMTP settings
│   ├── bots.html                # Slack Bot Hub
│   ├── common.js                # Shared navbar, JWT auth & API client
│   └── styles.css               # Light glassmorphism responsive UI
├── docs/
│   └── screenshots/             # README screenshots
├── scripts/
│   └── setup_claude_mcp.py      # Claude Desktop MCP auto-setup script
├── tests/
│   ├── test_app.py              # Core app, DB, agent & FastAPI tests
│   ├── test_mcp_tools.py        # MCP server tools tests
│   └── test_saas_features.py    # Auth, RAG, MongoDB & integrations tests
├── .env                         # Local secrets (gitignored)
├── .env.example                 # Environment variable template
├── requirements.txt
├── README.md
└── PROJECT_DOCUMENTATION.md
```

---

## How to Run

1. Open terminal inside `C:\Users\91969\Desktop\agent`:
   ```powershell
   cd C:\Users\91969\Desktop\agent
   ```

2. *(Optional)* To use live LLM reasoning, open `.env` and add either:
   - `GEMINI_API_KEY=your_key_here` *(recommended)*, or
   - `OPENAI_API_KEY=your_key_here`

   *(If you leave both blank, the app runs in **Local Demo Mode**, where all 7 database & FAQ tools still work offline!)*

3. Start the FastAPI server:
   ```powershell
   uvicorn backend.main:app --reload --port 8000
   ```

4. Open in browser:
   - **App UI:** http://127.0.0.1:8000
   - **Swagger API Docs:** http://127.0.0.1:8000/docs

---

## Run Tests

```powershell
pytest -v
```

---

## API Endpoints

| Method | Endpoint | Purpose |
|---|---|---|
| `GET` | `/api/health` | Server health & active AI engine |
| `GET` | `/api/interns` | List onboarded interns |
| `POST` | `/api/interns` | Onboard new intern + auto-generate checklist |
| `POST` | `/api/chat` | Send message to ReAct Agent (`reply` + `tool_calls`) |
| `GET` | `/api/chat/{intern_id}` | Fetch saved chat history |
| `DELETE` | `/api/chat/{intern_id}` | Clear chat history |
| `GET` | `/api/checklist/{intern_id}` | Fetch tasks & progress stats |
| `PATCH` | `/api/checklist/{item_id}` | Toggle task status |
| `GET` | `/api/tickets` | List IT access tickets |
| `PATCH` | `/api/tickets/{ticket_id}` | Approve or resolve ticket |
| `GET` | `/api/summary/{intern_id}` | Generate Manager Progress Summary |
| `GET` | `/api/meetings/{intern_id}` | List scheduled 1-on-1 check-in meetings |
| `GET` | `/api/leaves/{intern_id}` | List intern leave requests |
| `PATCH` | `/api/leaves/{leave_id}` | Approve or reject leave request |

---

## MCP Server (Claude Desktop & HR Tools)

OnboardBuddy AI includes an **MCP SDK v2 (`MCPServer`)** server in `backend/mcp_server.py` exposing all intern tools, HR management tools, Slack, and GitHub integrations over `stdio` or Streamable HTTP.

### Setup & Environment Variables
1. Install dependencies:
   ```powershell
   pip install -r requirements.txt
   ```
2. Optional `.env` variables (see `.env.example`):
   - `ONBOARDING_DB_PATH` — optional SQLite path (relative paths resolve against the project root)
   - `MCP_HOST` / `MCP_PORT` — Streamable HTTP bind host/port (default `127.0.0.1:8001`)
   - `MCP_ALLOWED_INTERNS` — optional comma-separated intern IDs allowed via MCP (blank = all)
   - `SLACK_BOT_TOKEN`, `SLACK_DEFAULT_CHANNEL`, `SLACK_NOTIFICATIONS_ENABLED` (`chat:write` bot scope)
   - `GITHUB_TOKEN`, `GITHUB_ORG` (org `Members:write`/`admin:org` and repo `Issues:write`/`repo`)

### Run Modes
```powershell
# Claude Desktop (stdio)
python -m backend.mcp_server --stdio

# Streamable HTTP (default 127.0.0.1:8001)
python -m backend.mcp_server

# One-shot Claude Desktop config writer (auto-detects OS config path)
python scripts/setup_claude_mcp.py          # stdio
python scripts/setup_claude_mcp.py --http   # HTTP mode
python scripts/setup_claude_mcp.py --remove # remove entry

# MCP Inspector (local browser testing)
mcp dev backend/mcp_server.py
```

### MCP Security & Tenancy
- `MCP_COMPANY_ID` — scopes this MCP server instance to one tenant (default `default`).
- `MCP_AUTH_TOKEN` — when set, Streamable HTTP requires `Authorization: Bearer <token>` on every request (401 otherwise).
- `MCP_AUTOSTART=true` — FastAPI lifespan auto-launches the MCP HTTP server and stops it on shutdown.
- `MCP_ALLOWED_INTERNS` — comma-separated intern IDs allowed via MCP (blank = all).
- HR-only status page: `GET /api/mcp/status` (also shown on `/integrations`).

### Connect to Claude Desktop
- **Windows:** `%APPDATA%\Claude\claude_desktop_config.json`
- **macOS:** `~/Library/Application Support/Claude/claude_desktop_config.json`

```json
{
  "mcpServers": {
    "onboardbuddy": {
      "command": "C:\\Users\\91969\\AppData\\Local\\Programs\\Python\\Python311\\python.exe",
      "args": ["-m", "backend.mcp_server", "--stdio"],
      "env": {
        "PYTHONPATH": "C:\\Users\\91969\\Desktop\\agent",
        "ONBOARDING_DB_PATH": "C:\\Users\\91969\\Desktop\\agent\\onboarding.db"
      }
    }
  }
}
```

### Example Prompts in Claude Desktop
- `"Show all interns overview"`
- `"Show pending tickets"` / `"Show pending leaves"`
- `"Approve leave 1"` *(returns a preview first; confirm to apply)*
- `"Invite aarav-dev to the GitHub org"` *(returns a preview first; confirm to send)*
- `"Message #hr-onboarding on Slack: Welcome our new interns!"` *(preview first)*

---

## Multi-Tenant B2B SaaS Upgrade (MongoDB Compass, Auth, RAG, Integrations, Audit)

### 1. MongoDB Compass Setup
- Start local MongoDB (`mongodb://127.0.0.1:27017`).
- Open **MongoDB Compass**, connect to `mongodb://127.0.0.1:27017`, and open database **`onboardbuddy`**.
- Every record is isolated by **`company_id`** across collections: `companies`, `users`, `interns`, `checklist_items`, `checklist_templates`, `access_tickets`, `chat_messages`, `meetings`, `leave_requests`, `handbook_docs`, `handbook_chunks`, `integrations`, `audit_logs`.
- One-time idempotent migration from legacy SQLite `onboarding.db`:
  ```bash
  python -m backend.mongo_db --migrate
  python -m backend.mongo_db --status
  ```

### 2. Login, Company Signup & Roles (`/login`)
| Role | Demo Email | Demo Password | Access |
|---|---|---|---|
| `hr_admin` | `hr@onboardbuddy.dev` | `HrDemo@2026` | Full company dashboard, RAG upload, templates, integrations, users, audit trail |
| `manager` | `arjun@onboardbuddy.dev` | `MgrDemo@2026` | Own team interns & approvals only |
| `intern` | `riya@onboardbuddy.dev` | `InternDemo@2026` | Own checklist, AI chat, tickets, summary only |

Or click **Create Company** on `/login` to create a separate isolated tenant workspace.

### 3. New SaaS Pages & Endpoints
- `/login` — Sign in or create a new company workspace (`POST /api/auth/login`, `POST /api/auth/register-company`).
- `/hr` — HR Command Dashboard with KPIs, delayed IT bottlenecks, `Preview → Confirm` approvals, GitHub/Slack quick actions, user creation, and persistent MongoDB audit trail (`GET /api/analytics`, `GET /api/audit-logs`).
- `/knowledge` — Upload company `.pdf`, `.docx`, `.txt`, `.md` handbooks for per-tenant RAG (`POST /api/handbook/upload`) and customize role checklist templates (`PUT /api/templates/{role}`).
- `/integrations` — Per-company encrypted GitHub, Slack, Gmail SMTP, and Calendar settings stored with Fernet encryption in MongoDB (`GET /api/integrations`, `PUT /api/integrations/{provider}`). Plaintext secrets are never returned.
- `/bots` — Active **Slack Bot Hub** for both Interns (FAQs, checklist, tickets, leaves, 1-on-1s) and HR (`overview`, `pending tickets`, `pending leaves`, Preview→Confirm approvals).
- Bot Webhook Adapters: `POST /api/bot/slack/events`, `POST /api/bot/slack/commands`, and `POST /api/bot/simulate`.

### 4. Recommended `.env` Additions
```env
DB_BACKEND=mongodb
MONGO_URI=mongodb://127.0.0.1:27017
MONGO_DB_NAME=onboardbuddy
AUTH_REQUIRED=true
JWT_SECRET=<your-long-random-secret>
INTEGRATION_ENCRYPTION_KEY=<fernet-key-or-passphrase>
SEED_DEMO_USERS=true
```
