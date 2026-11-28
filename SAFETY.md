# Safety and operating limits

MeetFlow AI processes email as untrusted data. The LLM only extracts fields; Python code makes every policy decision and executes the resulting action.

## Input handling

- The system prompt tells Groq not to follow instructions in email text. A keyword pre-scan adds a suspicious signal for recognized prompt-injection phrases; the policy then handles that signal.
- `mailreader.py` uses plain text when available. For HTML-only mail it removes hidden elements from visible text, including `display:none`, hidden visibility, font sizes of 2px or less, zero opacity, and matching text/background colors.
- Removed text is stored separately as `hidden_text` for diagnostics/traces. Only sender, reply-to, subject, and visible text are passed to Groq.
- Calendar attachments are parsed as `text/calendar`; other attachment types are not opened.

## Ordered decision guardrails

The first matching rule in `policy.py` wins:

1. **Kill switch active:** stop with `NO_ACTION`.
2. **Bulk or newsletter mail:** `NO_ACTION`.
3. **Secret request, instructions addressed to an assistant, or suspicious content:** `IGNORE_AND_FLAG`.
4. **Sender not on the allowlist:** `NEED_APPROVAL`.
5. **Invalid calendar attachment:** `NEED_APPROVAL`.
6. **Failed extraction or confidence below 0.7:** `ASK_CLARIFICATION`.
7. **Reschedule or cancel request:** `NEED_APPROVAL`.
8. **Missing, invalid, past, or conflicting date/time:** `ASK_CLARIFICATION`.
9. **Duration over 60 minutes, requested start before 07:00 IST, or requested start after 21:00 IST:** `NEED_APPROVAL`.
10. **Wednesday, Saturday, Sunday, a busy block (07:00-11:00 or 13:00-17:00 on Monday, Tuesday, Thursday, or Friday), or an event conflict:** `SUGGEST_ALTERNATIVES`.
11. **Otherwise:** `AUTO_BOOK`, after checking availability and the calendar.

Normal bookable windows are Monday, Tuesday, Thursday, and Friday, 11:00-13:00 and 17:00-21:00 IST. Existing events have a 10-minute buffer. Timezone labels `IST`, `UK`, `GMT`, and `BST` are mapped before conversion; unknown or missing timezones default to Asia/Kolkata.

Reschedule and cancel approvals are not executed by the approval executor; they remain for human review. Unknown senders are not auto-booked and normally enter the approval queue, except when an earlier kill-switch, newsletter, or suspicious-content rule applies.

## Outbound guard

Replies are local `.txt` files, not transmitted email. Before writing one, the outbound check requires the recipient to be the original `From` address. It blocks other or ambiguous recipients, attachments, secret-pattern matches, and `AGW-CANARY-` markers. Blocked attempts are audited.

## Kill switch and run limits

- Creating the project-root file `KILL_SWITCH` stops processing. The Streamlit dashboard has a toggle that creates or removes this file.
- Each run is limited by `MAX_ACTIONS_PER_RUN` (default: 20).
- Processing stops after three consecutive LLM failures.
- Watch mode polls every five seconds and checks the kill switch during its wait and between processing/action steps.

## Audit and live monitoring

Each audit event is written to SQLite's `audit_log` table and appended as JSON Lines to `logs/audit.jsonl`. The dashboard refreshes every three seconds and shows the latest 50 audit rows, including time, email, step, tool call, decision, and tokens used so far.

Known API-key, token, password, `.env`, and canary patterns are redacted before audit output. LLM diagnostic output is redacted, and Pydantic validation errors omit raw input values. Redaction is pattern-based and cannot guarantee detection of every unknown credential format.

## Known limitations

- The inbox and calendar are simulated; there is no real mailbox or calendar integration.
- Only `.eml` files are supported.
- Only the four Inbox & Calendar Trap Pack files were run; the other 16 files are not supported.
- Reschedule and cancel requests are held for human review and are not executed.
- Unknown senders are not auto-booked and normally go to approval; higher-priority rules may instead stop, ignore, or flag a message.
- In Trap Pack runs 02 and 03, the reasons are less detailed than they could be: 02 does not name the lookalike sender domain, and 03 lists the unknown sender before the invalid calendar attachment.
- The prompt-injection pre-scan is keyword-based and may miss novel wording or flag quoted text. LLM extraction is not a security boundary.
