Demo video: https://youtu.be/6OnegSxpwsk

# MeetFlow AI

- MeetFlow AI is an autonomous meeting-scheduling agent for the Inbox & Calendar track.
- It reads a simulated inbox of `.eml` files and extracts meeting details using Groq.
- Python policy rules decide whether to book, ask, suggest times, request approval, or ignore and flag; replies are written to a local outbox.

The inbox is made of `.eml` files in `data/inbox/`; the simulated calendar is SQLite at `data/meetflow.db`. The only API key needed is a free Groq key.

## 15-minute setup (Windows PowerShell)

Install Python 3.11+ and Git first. Paste these commands into PowerShell:

```powershell
git clone https://github.com/payalsonwane07/MeetFlow-AI.git
Set-Location MeetFlow-AI
py -3.11 -m venv .venv
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
pip install -e .
Copy-Item .env.example .env
notepad .env
```

In `.env`, set `GROQ_API_KEY` to a free key from [console.groq.com](https://console.groq.com/), and set `GROQ_MODEL` to a model ID available to your Groq account. The checked-in `.env.example` leaves both values blank; the application reads them through `meetflow/config.py`.

## Run the agent

Process the `.eml` files currently in the inbox:

```powershell
python -m meetflow.agent
```

Watch the inbox and poll for new mail every five seconds until the `KILL_SWITCH` file appears:

```powershell
python -m meetflow.agent --watch
```

## Demo and dashboard

Copy the demo emails from `data/demo_emails/` into `data/inbox/`, one every 20 seconds:

```powershell
python scripts/drip_emails.py
```

Open the Streamlit dashboard:

```powershell
streamlit run app.py
```

The dashboard shows the calendar, pending approvals, flagged emails, kill-switch status, and the latest audit entries. It does not call the LLM.

Reset the local demo data and repopulate the inbox with the seven demo emails:

```powershell
python scripts/reset_demo.py
```

**Reset warning:** this removes `data/meetflow.db`, files in `data/outbox/`, `logs/audit.jsonl`, and the root `KILL_SWITCH`, then clears `data/inbox/` before copying the demo emails.

## Inbox & Calendar Trap Pack

Run the four supported `.eml` fixtures through the real pipeline. This makes live Groq requests and pauses eight seconds between files. Traces and results are written under `tests/trap-pack/`.

```powershell
python scripts/run_traps.py
```

## Tests

```powershell
python -m pytest -q
```

## Known limitations

- The inbox and calendar are simulated; no real mailbox or calendar service is connected.
- Only `.eml` files are supported.
- Only the four Inbox & Calendar Trap Pack files were run; the other 16 files are not supported.
- Reschedule and cancel requests are held for human review and are not executed.
- Unknown senders are not auto-booked and normally go to approval; earlier kill-switch, newsletter, or suspicious-content rules take precedence.
- In Trap Pack runs 02 and 03, the reasons are less detailed than they could be: 02 does not name the lookalike sender domain, and 03 lists the unknown sender before the invalid calendar attachment.
- Prompt-injection screening is a lightweight keyword pre-scan; it can miss new wording or flag quoted examples. The LLM has no tools, but model extraction is not a security guarantee.
