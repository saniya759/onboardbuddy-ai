"""Shared constants and default onboarding templates for OnboardBuddy AI."""

from __future__ import annotations

DEFAULT_COMPANY_ID = "default"
DEFAULT_COMPANY_NAME = "OnboardBuddy Demo Org"
DEFAULT_COMPANY_SLUG = "onboardbuddy-demo"

ROLE_CHECKLIST_TEMPLATES: dict[str, list[dict[str, str]]] = {
    "backend": [
        {
            "day_range": "Day 1",
            "title": "Company Email & Slack Login",
            "description": "Activate your work email, join Slack #general and #engineering channels.",
        },
        {
            "day_range": "Day 1",
            "title": "GitHub Organization & Repo Access",
            "description": "Request and verify access to the company GitHub organization and backend repository.",
        },
        {
            "day_range": "Day 2-3",
            "title": "Local Python & FastAPI Environment Setup",
            "description": "Install Python 3.11+, clone the backend repo, configure .env, and run local server.",
        },
        {
            "day_range": "Day 2-3",
            "title": "Database & API Architecture Walkthrough",
            "description": "Review the database schema and test endpoints in Swagger UI (/docs).",
        },
        {
            "day_range": "Week 1",
            "title": "Complete First Starter Good-First-Issue",
            "description": "Pick an assigned starter bug/task, write unit tests, and raise your first Pull Request.",
        },
        {
            "day_range": "Week 2",
            "title": "Security, VPN & Production Monitoring Training",
            "description": "Complete IT security briefing, setup VPN access, and shadow an on-call review.",
        },
    ],
    "frontend": [
        {
            "day_range": "Day 1",
            "title": "Company Email & Slack Login",
            "description": "Activate work email and introduce yourself in #frontend and #design.",
        },
        {
            "day_range": "Day 1",
            "title": "GitHub & Figma Access Setup",
            "description": "Get access to the frontend GitHub repo and team Figma design files.",
        },
        {
            "day_range": "Day 2-3",
            "title": "Node.js & Frontend Dev Server Setup",
            "description": "Install Node.js LTS, run npm install, and launch the local UI dev server.",
        },
        {
            "day_range": "Day 2-3",
            "title": "UI Component Library & Style Guide Review",
            "description": "Read the design tokens, responsive rules, and reusable component docs.",
        },
        {
            "day_range": "Week 1",
            "title": "Build & Ship First UI Component PR",
            "description": "Implement a small UI enhancement from Figma and submit a PR for review.",
        },
        {
            "day_range": "Week 2",
            "title": "Accessibility & Cross-Browser Testing Check",
            "description": "Learn team QA checklist for mobile responsiveness and keyboard accessibility.",
        },
    ],
    "data": [
        {
            "day_range": "Day 1",
            "title": "Company Email & Slack Login",
            "description": "Activate work email and join #data-team and #analytics channels.",
        },
        {
            "day_range": "Day 1",
            "title": "Analytics Warehouse & GitHub Access",
            "description": "Request read-only analytics database credentials and GitHub repo access.",
        },
        {
            "day_range": "Day 2-3",
            "title": "Python Data Stack & Jupyter Setup",
            "description": "Set up virtual environment with pandas, numpy, and sample notebook templates.",
        },
        {
            "day_range": "Day 2-3",
            "title": "Data Privacy & PII Guidelines Review",
            "description": "Read company data governance rules before querying customer tables.",
        },
        {
            "day_range": "Week 1",
            "title": "Publish First Exploratory Analysis Report",
            "description": "Analyze last month's metrics and share findings with your mentor.",
        },
        {
            "day_range": "Week 2",
            "title": "Automated Pipeline & Dashboard Review",
            "description": "Shadow ETL scheduling and review production BI dashboard metrics.",
        },
    ],
    "devops": [
        {
            "day_range": "Day 1",
            "title": "Company Email, Slack & Cloud SSO Setup",
            "description": "Activate work email, MFA, and join #devops and #infra-alerts channels.",
        },
        {
            "day_range": "Day 1",
            "title": "GitHub, Docker & CI/CD Pipeline Access",
            "description": "Request access to infrastructure repositories, container registry, and GitHub Actions.",
        },
        {
            "day_range": "Day 2-3",
            "title": "Kubernetes & Cloud Staging Walkthrough",
            "description": "Configure kubectl/VPN access and review non-production cluster deployment manifests.",
        },
        {
            "day_range": "Week 1",
            "title": "Automate First CI Check or IaC Update",
            "description": "Submit a Terraform or GitHub Actions improvement PR with peer review.",
        },
        {
            "day_range": "Week 2",
            "title": "Observability, Alerts & Runbook Training",
            "description": "Review dashboards, log aggregation, and incident escalation runbooks.",
        },
    ],
    "qa": [
        {
            "day_range": "Day 1",
            "title": "Company Email, Slack & Jira Access",
            "description": "Activate work email and join #qa-engineering and release channels.",
        },
        {
            "day_range": "Day 1",
            "title": "Staging Environment & Test Accounts Setup",
            "description": "Verify access to QA staging builds, test data credentials, and bug tracker.",
        },
        {
            "day_range": "Day 2-3",
            "title": "Regression Suite & Automation Framework Tour",
            "description": "Run local Playwright/Pytest suites and review bug-reporting standards.",
        },
        {
            "day_range": "Week 1",
            "title": "Execute & Sign Off First Feature Test Plan",
            "description": "Write test cases for an upcoming sprint ticket and file clear reproduction steps.",
        },
        {
            "day_range": "Week 2",
            "title": "Add Automated E2E Test Coverage",
            "description": "Automate a critical user journey test and open a PR in the QA suite.",
        },
    ],
    "design": [
        {
            "day_range": "Day 1",
            "title": "Company Email, Slack & Design Channels",
            "description": "Activate work email and introduce yourself in #design and #product.",
        },
        {
            "day_range": "Day 1",
            "title": "Figma Organization & Design System Access",
            "description": "Request Figma editor seat and access shared component libraries and brand tokens.",
        },
        {
            "day_range": "Day 2-3",
            "title": "Typography, Color Tokens & UX Guidelines Review",
            "description": "Study accessibility contrast rules, spacing grid, and handoff conventions.",
        },
        {
            "day_range": "Week 1",
            "title": "Create First Wireframe & Prototype Review",
            "description": "Design a flow in Figma and run a critique session with product and frontend leads.",
        },
        {
            "day_range": "Week 2",
            "title": "Developer Handoff & QA Visual Polish",
            "description": "Prepare dev-ready specs and verify live staging UI against Figma designs.",
        },
    ],
    "general": [
        {
            "day_range": "Day 1",
            "title": "Company Email & Slack Login",
            "description": "Activate work email and join team communication channels.",
        },
        {
            "day_range": "Day 1",
            "title": "IT Portal & Workspace Access",
            "description": "Verify laptop security settings and request required tool access.",
        },
        {
            "day_range": "Day 2-3",
            "title": "Read Company Handbook & Policies",
            "description": "Review office timings, hybrid WFH rules, leave policy, and reimbursement steps.",
        },
        {
            "day_range": "Week 1",
            "title": "1-on-1 Alignment With Manager",
            "description": "Confirm 30-day learning goals and weekly check-in schedule.",
        },
    ],
}
