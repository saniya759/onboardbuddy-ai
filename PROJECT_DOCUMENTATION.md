# OnboardBuddy AI — Project Documentation

## 1. Overview
**OnboardBuddy AI** is a full-stack **Tool-Calling AI Agent** built with **Python, FastAPI, SQLite, Google Gemini (`gemini-flash-lite-latest`), and HTML/CSS/JavaScript**.

### Real-World Problem
When new interns or employees join a company, they often struggle with:
- Knowing which Day-1 to Week-2 setup tasks apply to their specific role
- Remembering where to request tool access (GitHub, VPN, Jira, Figma, AWS)
- Finding company policies (office timings, WFH, leaves, stipend, Git workflow)
- Updating their reporting manager on onboarding progress

This leads to repetitive questions for HR and engineering managers.

### Solution
**OnboardBuddy AI** acts as an autonomous onboarding buddy that understands natural-language requests in English, selects the right backend tools, and performs real actions in a persistent SQLite database.

---

## 2. Agent Type & How It Differs from a Normal Chatbot

| Aspect | Normal Chatbot | OnboardBuddy AI Agent |
|---|---|---|
| **Behavior** | Passive text-in, text-out | **Observe → Think → Call Tool → Observe Result → Reply** |
| **Actions** | Can only suggest ("Email IT team") | Executes real backend tools (creates tickets, books meetings, submits leaves) |
| **State / Memory** | Forgets across sessions | Persists interns, checklists, tickets, meetings, leaves, and chat history in SQLite |
| **Policy Accuracy** | May guess or hallucinate | Retrieves verified rules from the Company Handbook via `answer_company_faq` |

* **Modern LLM Pattern:** **Single Tool-Using (ReAct) Agent** (with conversation memory & handbook lookup)
* **Classic AI Taxonomy (Russell & Norvig):** **Goal-Based Agent** (with internal SQLite state)

---

## 3. System Architecture

```mermaid
flowchart TD
    UI["5-Page Frontend (HTML / CSS / JS)"] -->|REST API| API["FastAPI Backend (backend/main.py)"]
    API --> Agent["ReAct Agent Loop (backend/agent.py)"]
    Agent -->|Function Calling| Gemini["Gemini API (gemini-flash-lite-latest)"]
    Agent -->|Auto-Fallback on Error/No Key| Local["Local Demo Mode Router"]
    Agent -->|Executes| Tools["7 Backend Tools (backend/tools.py)"]
    Tools -->|Read / Write| DB[("SQLite Database (onboarding.db)")]
    Tools -->|Emails & .ics| Mail["Gmail SMTP (notifications.py)"]
    Tools -->|Meet Events| Cal["Google Calendar (calendar_service.py)"]
```

---

## 4. Folder Structure

```text
agent/
├── backend/
│   ├── __init__.py
│   ├── main.py                  # FastAPI server, API endpoints, and page routes
│   ├── agent.py                 # ReAct tool-calling loop (Gemini / OpenAI / Local fallback)
│   ├── tools.py                 # 7 agent tools, JSON schemas, and Company Handbook docs
│   ├── database.py              # SQLite schema, seeding, and CRUD helpers
│   ├── notifications.py         # Gmail SMTP email & .ics attachment sender
│   └── calendar_service.py      # .ics calendar invite & Google Calendar API integration
├── frontend/
│   ├── index.html               # Page 1: AI Chat Assistant + Agent Tool Trace
│   ├── checklist.html           # Page 2: Day-1 to Week-2 Checklist + Progress Bar
│   ├── tickets.html             # Page 3: IT Access Tickets + Raise/Approve Actions
│   ├── summary.html             # Page 4: Manager Summary, 1-on-1 Meetings & Leave Approvals
│   ├── interns.html             # Page 5: Manage & Onboard New Interns
│   ├── common.js                # Shared navbar, active intern state, and API client
│   └── styles.css               # Responsive dark-theme styling
├── tests/
│   └── test_app.py              # Automated pytest suite
├── .env                         # API keys & model config (not committed)
├── .env.example                 # Sample environment template
├── requirements.txt             # Python dependencies
├── README.md                    # Quick-start guide
└── PROJECT_DOCUMENTATION.md     # Full project & internship documentation
```

---

## 5. The 7 Agent Tools (`backend/tools.py`)

1. **`get_onboarding_checklist(intern_id, status_filter)`** — Fetches role-specific Day-1 to Week-2 tasks and completion percentage.
2. **`answer_company_faq(query)`** — Searches the Company Handbook for office timings, WFH, leave rules, stipend, VPN/IT security, and Git/PR workflow.
3. **`create_access_ticket(intern_id, system_name, reason, priority)`** — Creates an IT access ticket (`TKT-101`, `TKT-102`, ...) with duplicate-ticket protection and emails the IT team via Gmail SMTP.
4. **`update_onboarding_progress(intern_id, task_identifier, status)`** — Marks a checklist task `pending`, `in_progress`, or `completed` by ID or title keywords.
5. **`schedule_checkin_meeting(intern_id, topic, scheduled_date, scheduled_time)`** — Books a 1-on-1 check-in meeting (`MTG-101`, ...), sends an `.ics` calendar invite email, and creates a Google Calendar event if `credentials.json` is configured.
6. **`apply_intern_leave(intern_id, leave_date, leave_type, reason)`** — Submits a `casual`, `sick`, or `exam` leave request (`LVE-101`, ...) and emails the reporting manager.
7. **`get_manager_summary(intern_id)`** — Compiles readiness status, completed/pending tasks, and open IT blockers for the reporting manager.

### Sample Chat Prompts for Each Tool

| Tool | Example Prompt |
|---|---|
| `get_onboarding_checklist` | `"Show my onboarding checklist"` |
| `answer_company_faq` | `"What are the office timings, WFH policy, and stipend date?"` |
| `create_access_ticket` | `"I don't have access to GitHub and WireGuard VPN yet, please raise an urgent ticket"` |
| `update_onboarding_progress` | `"I have completed the GitHub access task"` |
| `schedule_checkin_meeting` | `"Schedule a 1-on-1 check-in with my manager tomorrow at 11:00 AM about my Week 1 tasks"` |
| `apply_intern_leave` | `"Apply for exam leave on 2026-12-18 because of my university semester exam"` |
| `get_manager_summary` | `"Generate an onboarding progress summary for my manager"` |

---

## 6. Multi-Page Web Interface

| Page | Route | Purpose |
|---|---|---|
| **AI Chat** | `/` | Distraction-free English chat with quick prompts & expandable **Agent Tool Trace** |
| **Checklist** | `/checklist` | Progress bar, `All` / `Pending` / `Completed` filters, and interactive checkboxes |
| **IT Tickets** | `/tickets` | Raise new access tickets and `IT Approve` / `Mark Resolved` actions |
| **Manager Summary** | `/summary` | Readiness report, scheduled 1-on-1s, leave approvals, and **Copy Summary Text** |
| **Interns** | `/interns` | Onboard new interns with auto-generated role checklists and switch active intern |

---

## 7. LLM Limitations Handled in This Project

* **Hallucination:** Grounded via `answer_company_faq` and live SQLite queries.
* **No Direct Action:** Solved using Function Calling + 7 backend tools.
* **Limited Context Window:** Solved with persistent SQLite storage across all tables.
* **API Downtime (`503` / `429`):** Handled with automatic 3x retry + silent **Local Demo Mode** fallback.
* **API Key Security:** Keys stored in `.env`, sent via `x-goog-api-key` header, and masked in error logs.

---

## 8. Setup, Run & Testing

```powershell
# 1. Navigate to project folder
cd C:\Users\91969\Desktop\agent

# 2. Configure .env (add GEMINI_API_KEY and GEMINI_MODEL=gemini-flash-lite-latest)

# 3. Run automated tests
pytest tests\test_app.py -v

# 4. Start the FastAPI server
uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

Open **http://127.0.0.1:8000** in your browser (and **http://127.0.0.1:8000/docs** for FastAPI Swagger API docs).
