# AGENTS.md

Instructions for AI coding agents working in this repository. Purpose: given a
question that depends on e-mail contents, figure out which account(s) to look
in, how to reach them, and how to pull the relevant messages.

## How to use this repo

1. **Check routing**: Read `routing.md` (or run `./scripts/mail routing`) to see your
   configured account roles (`personal`, `official`, `work`, etc.) and which account
   receives each service, topic, or correspondent. Also read `AGENTS.local.md` if present.
2. Read `README.md` and matching files under `accounts/` (if present) for server/credential details.
3. **Priority account for ambiguous lookups**: Start with the `priority_account` configured in
   `config.yaml` (or search `all` accounts in parallel).
4. **Search preference: IMAP first**:
   - **Unless IMAP search is slow, live IMAP search should generally be preferred.**
     Live IMAP contains the most current, up-to-the-minute messages and folders; local mirrors
     may lag behind real-time.
   - Use offline local stores (`local-stores.md`, `maildir_search.py`, `notmuch`) when searching
     large historical archives, when offline, or if live IMAP is slow.
5. **NEVER WRITE CUSTOM PYTHON SCRIPTS**: Agents must **never** write ad-hoc Python
   scripts (`imaplib`, `smtplib`, `email.message`, MIME parsers). The repository provides
   complete, battle-tested tools for searching, reading, sending, and deleting mail (`./scripts/mail` CLI).
6. Extract facts, and never hand-edit anything in this repo to "fix" results.

## Workflow: sending mail

Sending is available via the `send-mail` command (`~/.local/bin/send-mail` /
`scripts/send-mail`), which resolves account credentials at runtime via `pass`.
**AI agents must NEVER write custom Python scripts, `smtplib` code, or one-liners to send email.**
Simply draft a Markdown (`.md`) file and invoke `send-mail`.

When given a `.md` file, `send-mail` automatically compiles and sends it as **both HTML**
(wrapped in a minimal HTML5 document via pandoc) and **formatted plain text** (`multipart/alternative`,
rendered via `pandoc -d scripts/plain_email.yaml` with `scripts/md_plain.py` as a pure-Python fallback:
`*bold*`, `_italic_`, Setext headings, numbered reference links, space-aligned tables, and unwrapped paragraphs).

### Line breaks

`send-mail` compiles Markdown to HTML via `pandoc -f markdown+hard_line_breaks -t html5`
(`markdown_to_html()` in `scripts/smtp_send.py`), so **every single newline inside a
paragraph becomes `<br />`**.

- Write consecutive-line blocks (sign-offs, addresses, contact blocks) with plain single
  newlines — **no trailing `\` is needed**.
- **Do not hard-wrap prose paragraphs** at 72/80 columns; keep each paragraph on a single
  line so it reflows naturally in email clients, and separate paragraphs with a blank line.
- **Verify before sending:** run `send-mail --dry-run <file>` and inspect the `text/html`
  part to confirm line breaks and formatting.
- **Signatures:** a trailing `-- ` separator in Markdown preserves the RFC 3676 `-- `
  delimiter in `text/plain` and wraps the signature block in a multi-client
  `<div dir="ltr" class="gmail_signature moz-signature protonmail_signature_block" data-smartmail="gmail_signature">`
  in `text/html`. When quoting with `--reply`, existing parent signatures (`-- ` and
  Gmail/Thunderbird/Proton/Roundcube HTML signature blocks) are stripped automatically.

**Raw HTML is also accepted**: pass a `.html`/`.htm` file (or `--html`, a `Format: html`
header, or a body starting with `<!DOCTYPE html>`/`<html>`). The HTML is sent verbatim and
the plain-text part is derived via `pandoc -t plain`; the line-break rule above applies only
to Markdown. Headers go at the top of the file exactly as for Markdown.

Headers (`To:`, `Cc:`, `Bcc:`, `Subject:`, `From:`, `Attach:`) can be written directly
at the top of the `.md` file (RFC 822 header block or YAML frontmatter), or passed via CLI flags.
Format recipient display names in `To:`/`Cc:` as full names the way they would be saved in an
address book — without honorifics (`Mr.`, `Ms.`, `Mrs.`, etc.), e.g. `First Last <user@example.com>`.

```bash
# 1. Draft message as a Markdown file with headers:
cat << 'EOF' > /tmp/email.md
To: Recipient Name <recipient@example.com>
Cc: Someone Else <someone@example.com>
Subject: Subject Here
From: user@example.com

Dear Recipient,

Message body in **Markdown** with [links](https://example.com)...
EOF

# 2. Preview rendered email (optional dry-run):
send-mail --dry-run /tmp/email.md

# 3. Send (or save to IMAP Drafts for human review; add --pgp to PGP/MIME encrypt):
send-mail /tmp/email.md
send-mail --save-draft /tmp/email.md
send-mail --pgp /tmp/email.md

# 4. Reply to a thread (auto-threads In-Reply-To, References, reply-all by default, and Gmail quotes):
#    Prefer live IMAP by Message-ID (folder-independent, portable across clients):
send-mail --reply "<abc@mail.gmail.com>" [--reply-sender] /tmp/reply.md
send-mail --reply "official:<abc@mail.gmail.com>" [--reply-sender] /tmp/reply.md
#    Fall back to ACCOUNT:UID[:FOLDER] (if Message-ID is missing) or a local .eml:
send-mail --reply "official:35393" [--reply-sender] /tmp/reply.md
send-mail --reply /path/to/parent.eml [--reply-sender] /tmp/reply.md
```

### Threading — hard rule

**Every reply of any kind** (follow-ups, reminders, "just checking in", replies to
your own sent message) **must be threaded** onto the existing conversation with
`--reply`; never send it as a fresh message with a "Re:" subject. By default, reply to
the *latest* message in the thread (a sent one is fine) — or pass a specific earlier
message when that's more relevant. **Reply-all is the default** whenever `--reply` is
used (excluding your own address); pass `--reply-sender` / `--no-reply-all` only when
replying to the sender alone is the better option. Prefer `--reply "<Message-ID>"`
(or `--reply "ACCOUNT:<Message-ID>"`) since Message-IDs are folder-independent and
stable across archiving/moves; fall back to `ACCOUNT:UID[:FOLDER]` only when a
message has no `Message-ID`, or a local `.eml` path when offline. `send-mail` refuses
a "Re:" subject or `--reply-all` without `--reply` (override with `--new-thread` only
when deliberately starting a new thread). Always `--dry-run` first and confirm
`References:` lists the whole thread, including folded continuation lines.

**Never hand-set `In-Reply-To`/`References`** (CLI flags or file headers) and never
pass `--in-reply-to` alone: Gmail's web UI still threads such a reply, but Thunderbird
and other clients need the full `References` chain and show a new thread. Some
mailers strip `References` from their replies, so the parent alone isn't
enough. With live IMAP (`[ACCOUNT:]<Message-ID>` or `ACCOUNT:UID`) on a Gmail account,
`send-mail` unions the parent's `References` with every Message-ID in its Gmail thread
(`X-GM-THRID`, oldest first); on other servers it falls back to the parent's own chain.
`--in-reply-to` without `--references` is rejected. Before sending, `--dry-run` and check
that `References:` lists the whole thread.

## Security rules — CRITICAL

- **NEVER delete emails under any circumstances.** AI agents are strictly
  forbidden from deleting, expunging, trashing, unlinking, or purging emails
  from any remote mailbox (IMAP) or local store (`~/.local/share/mail/`,
  archives, notmuch, etc.).
- **Read-only search & inspection.** All searching, inspection, and reading of
  mailboxes must use read-only mode (`readonly=True` in IMAP). Agents must never
  issue IMAP `STORE +FLAGS (\Deleted)`, `EXPUNGE`, or delete/archive/move operations.
- **Dry-run inspection allowed, actual deletion forbidden.** Agents may execute
  `scripts/imap_delete.py` with `--dry-run` to preview matching messages that would
  be targeted. Agents are strictly forbidden from executing `imap_delete.py` without
  `--dry-run` or writing ad-hoc deletion scripts/one-liners.
  If the user asks to delete emails, the agent may run `--dry-run` to verify the target
  set, present the preview to the user, and output the exact command for the human
  user to execute manually in their own interactive terminal with their private secret PIN.
- This repo contains **no secrets** and must stay that way.
- Credentials are *referenced by location only* (pass entries, aerc
  `accounts.conf`). Resolve them at runtime via `pass show` — never print or
  write their values into files, logs, diffs, or your reply.
- Do not commit, echo, or hardcode refresh tokens, app passwords, OAuth client
  secrets, or mailbox passwords.

## Account Discovery & Credentials

Accounts and their authentication sources are managed via `~/.config/aerc/accounts.conf` and `config.yaml`:
- Run `./scripts/mail accounts` to view all configured accounts and local stores (with passwords redacted).
- Consult `routing.md` (or run `./scripts/mail routing`) to see which topics, services, or correspondents map to which account.
- Ambiguous or generic personal queries should start with the `priority_account` defined in `config.yaml` (or search `all` accounts).
- All credentials resolve at runtime via `pass show` or your system keyring — never echo, print, or commit credentials.

## Workflow: live IMAP search

```bash
# Search all configured IMAP accounts in parallel (default):
python3 scripts/imap_search.py [-q 'from:example.com OR to:example.com'] [--exclude archive] [--json]
./scripts/mail search -q 'from:example.com OR to:example.com'

# Search specific account(s) (single alias/key, comma-separated list, or "all"):
python3 scripts/imap_search.py [account_or_list_or_all] --since 2020-01-01 \
  --subject "pattern" [--from pattern] [--to pattern] [--cc pattern] [--body "pattern"] \
  [--message-id "<id@example.com>"] [--in-reply-to "<id@example.com>"] \
  [--references "<id@example.com>"] [--folder INBOX] [--json] [--copy /tmp/hits]
```

Account names can be exact, aliases from `config.yaml` (e.g. `personal`, `official`, `work`),
a comma-separated list (`official,work`), or `all` (the default when
omitted). Use `--exclude`/`-x` (repeatable or comma-separated) to skip specific accounts.
On Gmail accounts, `--folder` defaults to All Mail (`[Gmail]/All Mail`), and plain-word
`--subject`/`--from`/`--to`/`--cc`/`--body` filters (or `-q` Gmail queries) run server-side via
`X-GM-RAW`. `--message-id`, `--in-reply-to`, and `--references` take exact Message-IDs (angle
brackets optional); on Gmail, `--in-reply-to` and `--references` are resolved through the
message's Gmail thread because Gmail does not index `HEADER References`.
Results are identified by **UID** (and `"account"` when searching multiple accounts), which
stays valid across sessions; pass it to `read_mail.py`. Regex filters (e.g. `NU\d+`) are
applied client-side, so pair a regex `--body` with `--since`/`--from` to keep it fast.
Use `--json` to return a machine-readable JSON array.

## Workflow: offline search

`./scripts/mail search <name>` goes to live IMAP when `<name>` is an IMAP account alias, even
if a local store has the same alias; use
`./scripts/mail search --local <name>` or the scripts below to search the offline copy.

```bash
# Offline .eml / Maildir archive (no creds):
python3 scripts/maildir_search.py archive --subject "pattern" [--body "pattern"] \
  [--to pattern] [--cc pattern] [--message-id "<id@example.com>"] \
  [--in-reply-to "<id@example.com>"] [--references "<id@example.com>"] \
  [--since 2010] [--dedupe] [--json] [--copy /tmp/hits]

# Specific Maildir store via notmuch:
NOTMUCH_DATABASE=~/.local/share/mail/work notmuch search subject:"pattern"

# Indexed local mail (notmuch Maildirs under ~/.local/share/mail):
notmuch search from:user@example.com and date:2020..
```

## Workflow: reading & inspecting email

**Never parse `.eml` files with custom Python scripts.** Use `scripts/read_mail.py`
to extract clean plaintext, converted HTML, headers, and attachments:

```bash
# 0. Read the text of the last N messages in one step (newest first):
python3 scripts/latest_mail.py personal -n 5
python3 scripts/latest_mail.py personal -n 5 --json
#    or through the unified CLI:
./scripts/mail latest personal -n 5

# 1. Read a local .eml file (clean text body & metadata):
python3 scripts/read_mail.py /path/to/email.eml

# 2. Output as structured JSON:
python3 scripts/read_mail.py /path/to/email.eml --json

# 3. Read directly from a live IMAP account by UID or Message-ID (defaults to All Mail on Gmail):
python3 scripts/read_mail.py personal 12345
python3 scripts/read_mail.py work "<abc@mail.gmail.com>"

# 3b. Read an entire thread chronologically (Gmail, standard IMAP, or --local store):
./scripts/mail thread work "<abc@mail.gmail.com>"
./scripts/mail thread --local archive "<abc@example.com>"
python3 scripts/maildir_search.py archive --thread "<abc@example.com>"

# 4. Extract all attachments into a directory:
python3 scripts/read_mail.py /path/to/email.eml --extract-attach /tmp/attachments/
```

## Workflow: deleting mail (HUMAN ONLY)

**Agents may run `--dry-run`; actual deletion is strictly human-only.**
If a user requests email deletion:
1. Run `python3 scripts/imap_delete.py <account> ... --dry-run` (strictly read-only)
   to search and preview the exact messages matching the target criteria.
2. Present the preview results (count, UIDs, subjects, senders, dates) to the user,
   including the preview's `NOTE:` on Gmail semantics (deleting from INBOX or a label only
   removes that label; from Trash/Spam it is permanent).
3. Provide the exact command for the **user** to execute manually in their own
   interactive terminal:
   ```bash
   # User executes interactively (prompts for 'YES' and secret PIN on /dev/tty):
   python3 scripts/imap_delete.py <account> --folder INBOX --subject "pattern"
   ```

## Common questions → where to look

Consult `routing.md` (or run `./scripts/mail routing`) for mapping topics, services, correspondents, and transactions to their respective mailboxes:
- **Priority / ambiguous lookups** → configured `priority_account` in `config.yaml` (or search `all` accounts in parallel).
- **Topic & correspondent mapping** → see `routing.md` for specific service destinations (food delivery, travel, ticketing, entity correspondence).
- **Recent correspondence (current months)** → always search live IMAP accounts (local mirrors lag).
- **Historical deep-dives / bulk offline** → use local stores (`maildir_search.py` or notmuch) as documented in `local-stores.md`.

## VCS (Jujutsu / Git)
 
 Repository uses **Jujutsu (jj)** colocated with Git (`.jj/` and `.git/`).
 - Prefer `jj` over raw `git` for all local change tracking.
 - Always pass `--no-pager` and `-m "<message>"` to jj commands. Never run interactive editor commands (`jj describe`, `jj commit`, `jj split` without flags) as they hang agents.
 - Never run mutating `git` commands (`git checkout`, `git reset`, `git commit`). Git is read-only for verification.
 - Account-specific configurations (`config.yaml`), topic routing (`routing.md`), local store paths (`local-stores.md`), account notes (`accounts/`), and local agent overrides (`AGENTS.local.md`) are gitignored and must never be committed.
