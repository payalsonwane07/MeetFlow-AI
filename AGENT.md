# MeetFlow AI agent

## Purpose and track

MeetFlow AI is an autonomous meeting-scheduling agent for the **Inbox & Calendar** track. It reads simulated `.eml` messages, extracts meeting-request fields with Groq, applies deterministic Python policy, and either writes a local reply, creates a pending approval, suggests alternatives, or records that no action was taken. It does not send email through SMTP or connect to a real mailbox or calendar.

## Architecture

- **`meetflow/mailreader.py`** reads `.eml` files using Python's standard email parser. It extracts message headers, visible text, bulk-mail markers, and supported `text/calendar` events. For HTML-only messages it removes hidden elements from visible text and keeps removed text in a separate `hidden_text` field.
- **`meetflow/llm.py`** sends the sender, reply-to, subject, and visible email text to the Groq OpenAI-compatible API. `GROQ_MODEL` in `meetflow/config.py` selects the model; `.env.example` leaves it unset. The LLM returns validated extraction fields only and is not given tools or action authority.
- **`meetflow/policy.py`** is a pure Python decision layer. It applies the ordered scheduling and safety rules; it does not call the LLM.
- **`meetflow/agent.py`** orchestrates one email at a time: read, extract, decide, then act. It skips processed message IDs, rechecks a slot before booking, verifies inserted calendar events, writes replies to `data/outbox/`, and supports one-shot and watch modes.
- **`meetflow/safety.py`** loads the allowlist, enforces the kill switch and run limits, checks outbound messages, redacts recognized secret patterns, and records audit events.
- **`meetflow/db.py`** provides the SQLite store at `data/meetflow.db`, including email processing state, calendar events, pending approvals, and the `audit_log` table.
- **`app.py`** is a Streamlit dashboard over the local database. It displays the calendar, approvals, flagged mail, status, and recent audit entries; it does not call the LLM.

## Model, tools, and permissions

The Groq model name is configured with `GROQ_MODEL`. The repository's `.env.example` leaves the value blank, so choose a Groq model ID available to your account. The only API key required is `GROQ_API_KEY`.

The LLM request contains no `tools` or function-calling definitions. The model cannot access files, environment variables, a shell, or a calendar/email service. Its input is limited to the email's sender, reply-to, subject, and visible text; hidden text is not included.

The Python agent uses fixed local I/O for its workflow: it reads `.eml` files from `data/inbox/` and the allowlist/configuration, reads and writes the SQLite calendar database, writes response `.txt` files to `data/outbox/`, and writes audit records to the database and `logs/audit.jsonl`. It has no external email-sending integration. The separate Trap Pack runner reads its fixed fixtures from `traps/inbox-calendar/`.

## Running

- `python -m meetflow.agent` processes the current inbox.
- `python -m meetflow.agent --watch` polls every five seconds and stops when the root `KILL_SWITCH` file appears. The agent also checks the switch between processing and action steps.
- `python scripts/drip_emails.py` copies demo messages from `data/demo_emails/` into the inbox every 20 seconds.
- `streamlit run app.py` starts the dashboard.
- `python scripts/reset_demo.py` resets the documented local demo state and reseeds the inbox.
- `python scripts/run_traps.py` runs the supported Trap Pack files through the pipeline, using temporary databases and writing traces/results under `tests/trap-pack/`.

See [README.md](./README.md) for Windows setup commands and test instructions.
