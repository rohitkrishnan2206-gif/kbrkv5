# LogFix AI V2

Multi-cloud log investigation console (AWS CloudWatch, Azure Log Analytics, GCP Cloud Logging) plus a repository coding assistant.
Tool-using AI agents, execution traces, runbook search, scheduled collection, incident detection, persistent history, authenticated admin.

## Run it (2 minutes, no cloud account, no API keys)
    cd backend
    python -m venv .venv && . .venv/bin/activate        # Windows: .venv\Scripts\activate
    pip install -r requirements.txt
    python -m app                                       # http://127.0.0.1:8000
Or `./run.sh` (macOS/Linux) / `run.bat` (Windows). The UI is prebuilt in `frontend/dist`, so Node is not needed to run it.

1. Open http://127.0.0.1:8000. The first-run admin login is in `backend/data/initial_admin_password.txt` (you must change it).
2. **Sources** > the *Demo cloud* source > inject **connection_pool**. Three incidents appear.
3. **Incidents** > open one > **Investigate**. Read the evidence, the "x of y verified" badge and the execution trace.
4. **Chat**: "why is payment-service failing?". **Code**: ask about `sample-payment-service` (the bug the demo points to is in `db.py`).

## Turn on real AI
Admin > LLM: choose **bedrock** (Claude via Converse; use an instance role or keys) or **azure_openai**, then **Test**.
Until you do, the app uses a *heuristic provider* (fixed tool plan, no reasoning). The UI labels it "heuristic (no LLM)".

## The 9-agent incident pipeline
Runs on every new incident (switch in Administration > Detection, hourly cap applies) or on demand with **Run pipeline** on an incident.
| # | Agent | What it really does | Uses AI model |
|---|---|---|---|
| 1 | Log Monitor | Measures the error spike vs the last hour and names the anomaly | yes (fallback: rule-based title) |
| 2 | Data Sanitizer | Re-scans evidence for PII/secrets, SHA-256 fingerprint | no |
| 3 | Dedup Engine | Same fingerprint within 30 min across sources = duplicate; duplicates skip alerts and tickets | no |
| 4 | Classifier | 0-100 score from severity, volume, blast radius, trend, business path; P1-P4; category. Every point is explained | no |
| 5 | RCA Correlator | Tool-using agent, evidence-checked root cause | yes |
| 6 | Recommender | Fix steps, auto-remediation plans (never executed), verification, rollback, resolution estimate (from your own resolved incidents; labelled baseline until 3+ exist) | yes (fallback: your runbook, then built-in playbooks) |
| 7 | Notifier | Dashboard, Slack/Teams, PagerDuty, email, each with its own minimum priority; one failing channel does not block others | no |
| 8 | Documenter | Resolution guide: PDF, TXT, MD download | yes (summaries only) |
| 9 | ServiceNow | Creates one ticket per incident (impact/urgency from priority) | no |

The **Agents** page shows all 14 agents (9 above + collector, scheduler, chat, code assistant, PR reviewer): running / idle / error / not configured, last result, 24h counts, average time.
A failed stage never stops the later ones. Alerts and the guide still go out if the AI model is down.

## GitHub
Code assistant > Link a GitHub repository: URL (+ token for private repos). LogFix clones it (shallow) and shows a **webhook URL and secret** once. In GitHub add the webhook (content type JSON; Pushes + Pull requests):
- **push** to the tracked branch: re-sync automatically
- **pull_request** opened/updated: the PR Reviewer runs (rule checks + AI if configured); comment is posted only if you enable it
- **Open pull request** on an approved proposal: creates a branch, commits, pushes, opens the PR (needs a write token and "Allow opening pull requests")
Webhooks need HMAC signature, duplicate deliveries are ignored. Set `LOGFIX_PUBLIC_URL` so the URL shown is the public one. The server needs `git` (the Dockerfile installs it).

## GitHub Actions failures (CI)
Log sources > Add source > **GitHub Actions (CI failures)**. Give the repository URL and a **fine-grained token** for that one repository:
- **Actions: read** (needed) to list failed runs and download job logs.
- **Contents: read** (optional) adds the files and commits changed since the last passing run, and the workflow file. Without it those parts are simply left out.

Each failed job (conclusion failure, timed out or startup failure) becomes one log record and, at once, an incident (`CI failed: <workflow> > <job> > <step>: <first real error line>`). The same error on the same job groups into one incident with a counter, so a flaky test does not flood the inbox. Optional filters: branches and workflows.
The incident page shows a **GitHub Actions failure** card: the failing step, the log around the error, what changed since the last passing run, the workflow file, earlier failures, and a link to the job.
The pipeline knows CI: categories (test failure, build error, dependency, secret/permission, timeout/flaky, runner, workflow file), a "main/release branch" priority factor, CI playbooks, and a `get_ci_failure` tool for the RCA agent and chat.
**Draft a fix**: if the same repository is linked in Code assistant, the incident card can ask the code assistant to read the code and *propose* an edit; a person reviews it (and can open a PR as before).
**Instant alerts**: after saving, the source card shows a webhook URL and a secret (shown once). In GitHub: Settings > Webhooks > Add webhook, content type JSON, event **Workflow jobs**. The schedule (default every 5 minutes) is the backup. CI failures have their **own automatic-analysis cap** (Administration > Incident detection) so a noisy repository cannot use up the analysis meant for production.
LogFix never re-runs jobs, cancels runs or pushes code from here. Tested against a mocked GitHub API only.

## Chat
- **History** grouped by Today / Yesterday / This week / Past 30 / Past 60 days, with search (titles and messages) and a filter by agent.
- **+ menu**: saved **Prompts**, **Agents**, **Sources** (only read the sources you tick), attach files, attach an incident.
- **Answer mode**: Auto, Quick answer (fewer tool calls, cheaper) or Deep investigation (more tool calls).
- **Context panel**: Assets (attach incidents; files in this chat), Agents, Prompts (save, share with the team, reuse).

## Agent builder
Build your own assistants (like custom GPTs), from the **Agent builder** page:
- **Personal agent**: only you can use it; it works as soon as you save it. Anyone signed in can build one.
- **Team agent**: analysts and admins can build one; **an admin must approve it** before others can use it. Changing an approved team agent sends it back for approval. An admin cannot approve their own agent when another admin exists. Access can be everyone or analysts and admins only.
- Settings: name, description, instructions (with **Help me write**), conversation starter, up to 4 starter prompts, model (from the configured provider), reasoning effort (2/4/6/8 tool calls), skills (which read-only tools) and data sources (which log sources), and a daily token limit.
- **Preview** runs the unsaved agent with the same rules and limits. Previews share a daily limit of 500,000 tokens.
What a builder cannot change: the fixed safety rules come first in the prompt and win over the instructions; every tool is read-only; the source limit is enforced inside the tools (not just asked for in the prompt); the daily token cap stops the agent for the day. Usage and cost shows each agent separately.

## Code workspace, uploads, attachments
- **Code assistant > Workspace**: file tree, code viewer with line numbers, **Changes** (AI proposals as diffs, uncommitted changes, commit history with diffs) and a chat on the right.
  Chat scope is **Selected files** (up to 8, read into the conversation) or **Whole repository** (the AI explores with tools within a step limit and says which files it read).
  Secret files (.env, keys) are never shown, and secret-looking values are masked.
- **Knowledge base upload**: PDF, Word (.docx), Markdown, text, JSON, YAML, CSV, logs. Scanned PDFs (no text layer) are rejected; there is no OCR. Re-uploading a file with the same name replaces it.
- **Chat attachments**: images (PNG, JPEG, GIF, WebP, 5 MB), documents (10 MB), up to 4 per message. Images need a vision-capable model (Bedrock Claude / Azure OpenAI GPT-4o class); with no model the chat says it could not look at the image. Documents are sent as text.

## Tests
    cd backend && pip install -r requirements-dev.txt && python -m pytest -q      # 239 tests

## Honest limitations (read before relying on it)
- **Connectors were tested against mocks/stubs only**, not live AWS/Azure/GCP. Expect to fix small things on first real contact.
- **PagerDuty, SMTP, ServiceNow and the GitHub REST/push paths were tested against stub servers and a local git repo, never against the real services.**
- **Auto-remediation is advice, not automation.** Nothing is executed.
- **Resolution estimate** is learned from your resolved incidents. Until 3+ similar ones exist it is a generic baseline, and says so.
- **The Classifier is a rule-based score**, not a trained model. The factors are shown so you can disagree with it.
- **Without an AI model** the Monitor, RCA, Recommender, Documenter and PR reviewer fall back to rules and runbook text. The UI labels this "heuristic (no LLM)".
- **PR review sees the diff only** (not the whole project at the PR commit). It can miss problems and be wrong.
- **Retrieval is BM25 keyword search, not embeddings.**
- **SQLite, single instance.** On Render free tier the disk is wiped on redeploy/sleep: use a persistent disk or you lose logs, users, linked repos and clones.
- **Encryption key lives on the same disk as the DB by default.** Set LOGFIX_SECRET_KEY.
- **The code assistant cannot run code or tests.** Review every diff.
- **No TLS in the app**: the platform proxy terminates it.
- **Docker/compose files were not executed** in the build environment.
- **Fingerprint algorithm changed to SHA-256**: incidents from an older database will not merge with new ones.
- Redaction is regex-based; it will miss unusual secret formats.
- **GitHub Actions collection was tested against a mocked GitHub API only.** The error-line picker is a heuristic; for unusual tools it may pick a less useful line (the full excerpt is always shown).
- **Agent builder agents are prompt-configured, not trained.** Instructions shape answers but cannot remove the fixed rules or add write actions. Model choice per agent works only with Bedrock or Azure OpenAI, and the model or deployment must exist in your account.

## Layout
    backend/app/{api,agents,connectors,llm,kb,services}  backend/tests  frontend/src  deploy/  sample_repo/


## Incident inbox, Health, Usage and cost

**Incident inbox (Incidents page)**
- Boxes on the left, incidents on the right. Drag one incident, or tick several and drag them, onto a box, Archived or Trash. The same actions are on buttons for keyboard and touch use.
- Seen: opening an incident marks it seen with your name. Unseen incidents are bold. New events on a seen or archived incident bring it back, unseen.
- Archive: out of the way, returns on new events. Trash: hidden everywhere; an admin can delete for good. Old logs never recreate a deleted or resolved incident; only newer events can.
- Mute: no incident, no AI analysis and no alert for that error for a set time or until unmuted. Muted errors stay listed with their latest count.
- Rules: file new incidents by service, title text or severity into a box, mark them seen or archive them on arrival (archiving skips AI analysis and alerts).
- Every inbox action is written to the audit log. Viewers can read but not change anything.

**Health page**: one status for scheduler, log sources (stale or failing), AI model, agents, alerts, inbox backlog, storage and AI budget.

**Usage and cost page**: every model call is recorded (feature, incident, tokens, time, result). Cost is an estimate from an editable price table; the cloud invoice is the real figure. An optional daily budget raises a Health warning; it does not stop the AI.

Not covered: seen is shared by the team (not per user), boxes are shared, rules cannot be reordered in the UI, and usage is only recorded from the day this version is installed.

## Risk dashboard

A read-only page for risk and oversight users (the viewer role is enough).
- Overall red / amber / green status, driven by ten risk indicators with targets: open critical and high incidents, high-severity incidents nobody looked at for over an hour, time to first look, time to resolve, repeat incidents, aged open incidents, log sources not collecting, muted errors still happening and alerts that failed to send.
- Each indicator shows its value, its target, whether it is within target, and the change against the previous period.
- New incidents per day or week by severity, a service table with a red / amber / green status and the reason, open incidents by age, and the most common problem types.
- Targets are starting values. An admin sets them on the page. A PDF summary can be downloaded for committees.

Limits: figures cover only what LogFix collects; time to first look exists only from the day the inbox was installed; all history is lost if the database is wiped, so trends need persistent storage.


## Metrics page (Grafana)

One **Metrics** page for every cloud. Grafana runs privately inside LogFix and appears inside the LogFix page; people sign in with their LogFix account only.

**Switch it on (Render)**
1. Environment: add `LOGFIX_GRAFANA_MODE=bundled` (and `LOGFIX_PUBLIC_URL` if Render's own URL is not the one people use).
2. Redeploy. Grafana needs roughly 300 MB more memory; a 512 MB instance may run out.
3. Give each cloud's existing source credentials read access to metrics:
   Azure: *Monitoring Reader* on the subscription (add the subscription ID on the source).
   AWS: *CloudWatchReadOnlyAccess* plus `ec2:DescribeInstances` (keys, not a role, on Render).
   GCP: *Monitoring Viewer*.
4. Administration > Integrations > Grafana > **Sync now**.

**What happens automatically**
- Every AWS / Azure / GCP log source becomes a Grafana data source with the same credentials. Its cloud gets a tab on the Metrics page and a folder with Grafana's ready-made dashboards for that cloud. Adding, editing or deleting a source updates Grafana.
- A "LogFix" contact point is added to Grafana and set as where alerts go (only if Grafana's alert routing has not been customised). Alerts arrive as incidents with severity from the `severity` label and service from the `service` / `instance` label; "resolved" alerts resolve the incident. Mutes, inbox rules, the agent pipeline, notifications and the risk dashboard all apply.
- LogFix incidents are marked on the graphs of the imported dashboards.
- On an incident, **View metrics** opens the Grafana panel of the alert, or a dashboard you mapped to that service, at the incident's time.

**Security**: Grafana listens on 127.0.0.1 only. LogFix's /grafana proxy needs a LogFix sign-in cookie, removes anything the browser sends that could impersonate a user, and passes the user and role (viewer > Viewer, analyst > Editor, admin > Admin). Grafana's own login form, sign-up, live updates, public dashboards and external snapshots are off.

**Limits**
- Developed and tested against a simulated Grafana only. The Grafana settings, data source formats and dashboard import follow Grafana's documentation but must be proved on a real deployment.
- Memory and disk-used metrics need an agent on each VM (CloudWatch agent, Azure Monitor agent, Ops Agent). Cluster metrics need Container Insights or Prometheus switched on.
- Without a persistent disk, dashboards people build in Grafana are lost on redeploy (data sources and the ready-made dashboards come back on the next sync).
- Grafana Live (streaming updates) is off because the proxy does not carry websockets; dashboards refresh normally.
