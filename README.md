# Email Access, Search & Sending Toolkit

A command-line and AI-agent-friendly toolkit for searching, inspecting, reading,
sending, and safely managing email across multiple IMAP accounts and local mail
stores (Maildir and `.eml` directory trees).

Built for power users and AI coding assistants (like Antigravity / Claude / OpenCode),
providing battle-tested tools to prevent ad-hoc, fragile email scripts.

---

## Key Features

1. **Unified Front-Door CLI (`./scripts/mail` / `mail_cli.py`)**:
   - `mail routing` — view account roles and service mappings.
   - `mail accounts` — inspect configured accounts and local stores (passwords redacted).
   - `mail search` — search live IMAP accounts or offline local stores.
   - `mail read` — inspect `.eml` files or live IMAP messages (by UID or Message-ID) as clean text, HTML, or JSON.
   - `mail thread` — read an entire email thread chronologically (live IMAP via Gmail `X-GM-THRID`, RFC 5256 `THREAD=REFERENCES`, or `Message-ID`/`References` walk; `--local` / offline stores via `maildir_search.py --thread`).
   - `mail latest` — read the text of the last N messages in one step (newest first).
   - `mail send` — draft in Markdown or raw HTML; sends HTML + plain text with threading (plus optional `--pgp` PGP/MIME encryption or `--save-draft` to IMAP Drafts).
   - `mail delete` — preview deletions with `--dry-run`; mutating deletion requires human PIN.

2. **Search Strategy (IMAP First)**:
   - **Unless IMAP search is slow, live IMAP search is generally preferred.**
     Live IMAP provides real-time access to the newest messages, folders, and read states.
   - Offline local stores (`maildir_search.py`) are used for large historical archives,
     offline work, or when remote IMAP connections are slow.

3. **Markdown/HTML Email Sending (`send-mail` / `smtp_send.py`)**:
   - Write emails in Markdown (or raw HTML: `.html` file or `--html`) with RFC 822 headers or YAML frontmatter.
   - Automatically compiles to `multipart/alternative`: a minimal HTML5 document via pandoc (with multi-client `gmail_signature` / `moz-signature` / `protonmail_signature_block` wrapping for trailing `-- ` signatures) plus formatted plain text (`scripts/plain_email.yaml` + `scripts/plain_email.lua`, with pure-Python `scripts/md_plain.py` fallback — `*bold*`, `_italic_`, Setext headings, numbered reference links, space-aligned tables, unwrapped paragraphs, and preserved RFC 3676 `-- ` signature delimiters).
   - Full support for `--reply` and `--reply-all` with RFC 5322 threading headers (`In-Reply-To`, `References`), automatic parent signature stripping, and quotation blocks.

4. **Human-Gated Safe Deletion (`imap_delete.py`)**:
   - AI agents are strictly restricted to `--dry-run` previews.
   - Actual email deletion is impossible to automate: requires a controlling interactive terminal (`/dev/tty`), explicit confirmation, and a secret passphrase (stored as a salted scrypt hash) known only to the human user.
   - Deletes exactly the previewed messages: addressed by UID, re-verified (UIDVALIDITY plus Message-ID/Date/From/Subject) right before flagging, and removed with `UID EXPUNGE` so other `\Deleted` messages in the folder are untouched.
   - The preview explains Gmail semantics: deleting from INBOX or a label only removes the label; from Trash/Spam it is permanent.

5. **Separation of Concerns**:
   - Generic, reusable tools live in `scripts/`.
   - User-specific account settings, local paths, and aliases live in `config.yaml` (gitignored).
   - Topic and service routing live in `routing.md` (gitignored).

6. **Gmail Filters (`gmail_filters.py`)**:
   - Turns a small YAML/JSON spec into Gmail's importable filter XML (`mailFilters.<account>.xml`), one file per account.
   - Lists for `from`/`to`/`subject`/`hasTheWord` are OR-joined the way Gmail needs (`subject: [receipt, invoice]` → `(receipt OR invoice)`); friendly aliases (`archive`, `markAsRead`, `neverSpam`, `important`, `category`) keep specs readable.
   - Validates hard: unknown keys (typos), filters with no match condition or no action, and size/importance conflicts are rejected before Gmail sees them, with `--print-search` showing the equivalent Gmail search string to test first.
   - Filters cannot be created over IMAP: import the generated file in Gmail → Settings → Filters and Blocked Addresses → Import filters (create labels and verify forwarding addresses first).

---

## Backend Support (Generic IMAP vs. Gmail vs. Offline Maildir)

| Feature / Tool | Generic IMAP | Gmail / Workspace (`X-GM-EXT-1`) | Offline Maildir / `.eml` |
|---|---|---|---|
| **Search (`mail search`)** | `--subject`, `--from`, `--to`, `--cc`, `--body`, `--message-id`, `--in-reply-to`, `--references`, `--since`, `--until`, `--folder` (`INBOX` default), multi-account `all` & `--exclude` | Same, plus **`-q` / `--query` (`X-GM-RAW` full Gmail syntax)**, server-side UTF-8 word search, `X-GM-THRID` resolution for `--in-reply-to`/`--references`, and **`[Gmail]/All Mail` default folder** | `maildir_search.py` (`--subject`, `--from`, `--to`, `--cc`, `--body`, `--message-id`, `--in-reply-to`, `--references`, `--since`, `--until`, `--dedupe`, `--copy`); no credentials or network needed |
| **Read (`mail read`)** | Read by UID or `<Message-ID>` (`INBOX` default), `--json`, `--html`, `--raw`, `--extract-attach` | Same, with **`[Gmail]/All Mail` default folder** | Read any local `.eml` file (`mail read /path/to/msg.eml`) |
| **Full thread (`mail thread` / `--thread`)** | RFC 5256 `THREAD=REFERENCES` when advertised, or `Message-ID`/`References` header walk fallback (`read_mail.py --thread` / `imap_search.py --thread`) | **Gmail-specific `X-GM-THRID`** over `[Gmail]/All Mail` (fetches entire conversation chronologically) | `mail thread [--local] <store> <Message-ID\|.eml>` / `maildir_search.py --thread` (header-link graph across the store) |
| **Latest N (`mail latest`)** | Fetches newest N messages by UID (`INBOX` default) | Same | Not supported |
| **Send & reply (`send-mail` / `mail send`)** | Any SMTP server; `--reply` by `ACCOUNT:UID` or `<Message-ID>` uses parent's `References`; optional `--pgp`/`--pgp-key` RFC 3156 encryption; `--save-draft` appends to `\Drafts`; auto-saves sent copy to `\Sent` for non-Gmail relays | Same, plus **Gmail-specific `X-GM-THRID` union** to reconstruct full `References` chains even when mailers drop them; `[Gmail]/All Mail` default for `--reply` | `--reply /path/to/parent.eml` works offline using the `.eml`'s own `References` |
| **Safe delete (`imap_delete.py`)** | UID-verified `UID EXPUNGE` (requires `UIDPLUS`, RFC 4315); `--dry-run`, `--setup-secret`, `--verify-secret` | Same (note: deleting from `INBOX` or a label only removes that label; deleting from Trash/Spam is permanent) | Not supported (read-only) |
| **Filter XML (`gmail_filters.py`)** | Not supported | **Gmail-specific** (generates `mailFilters.<account>.xml` for manual import) | Not applicable |

> **Note on `mbox`:** Single-file `mbox` archives are **not** directly supported by `maildir_search.py` (which scans Maildir `cur/`/`new/` directories and `.eml` trees). Convert `mbox` archives to Maildir (e.g. via `mb2md`) to search them with this toolkit.

---

## Getting Started

### Requirements

- **Python 3.12+** and **PyYAML** (or **[`uv`](https://docs.astral.sh/uv/)**, which manages the Python environment and dev tools automatically via `uv sync`).
- **[`pandoc`](https://pandoc.org/)** on `PATH` — used for Markdown ↔ HTML compilation in `send-mail` and HTML rendering in `read_mail.py` (`scripts/md_plain.py` provides a pure-Python Markdown → plaintext email converter/fallback if `pandoc` is not installed).
- **`~/.config/aerc/accounts.conf`** — account endpoints and credential commands are read in [aerc](https://aerc-mail.org/)'s INI format (installing `aerc` itself is optional, though convenient as an interactive companion client).
- **[`pass`](https://www.passwordstore.org/)** *(recommended)* — or any CLI credential manager invoked via `source-cred-cmd` / `outgoing-cred-cmd` in `accounts.conf`.
- **[`notmuch`](https://notmuchmail.org/)** *(optional)* — for fast full-text indexing of local Maildir archives.
- **[`fzf`](https://github.com/junegunn/fzf)** *(optional)* — for interactive search browsing (`mail search -i ...`).

### 1. Configuration

1. Copy the example configuration:
   ```bash
   cp config.example.yaml config.yaml
   ```
2. Adjust `config.yaml` with your preferred default timezone, priority account, account aliases, and local store paths.
3. (Optional) Copy and customize topic routing:
   ```bash
   cp routing.example.md routing.md
   ```
4. Configure accounts in `~/.config/aerc/accounts.conf` (standard aerc format) with IMAP/SMTP endpoints and `pass` commands.

### 2. Set Up Human Deletion Secret

Configure your private passphrase (at least 8 characters) for interactive deletions:
```bash
python3 scripts/imap_delete.py --setup-secret
```
This stores a salted scrypt hash in `~/.config/aerc/.delete_secret_hash` (mode `0600`).
You can test that you still remember your passphrase without connecting to IMAP:
```bash
python3 scripts/imap_delete.py --verify-secret
```
Secrets set up before the switch to scrypt still work, but you are prompted to re-run
`--setup-secret` to upgrade them.

### 3. Optional: Symlink into `~/.local/bin`

Use **symlinks** (not hardlinks, so scripts resolve sibling modules cleanly):
```bash
ln -sf "$PWD/scripts/mail_cli.py" ~/.local/bin/mail
ln -sf "$PWD/scripts/smtp_send.py" ~/.local/bin/send-mail
```

---

## Tooling & Workflows

### Unified CLI
```bash
# View topic routing and account roles
./scripts/mail routing

# List configured accounts (credentials redacted)
./scripts/mail accounts

# Search all configured IMAP accounts in parallel (default; All Mail on Gmail)
./scripts/mail search -q 'from:example.com OR to:example.com'
./scripts/mail search --exclude archive --subject "receipt" --since 2024-01-01 --json

# Interactive fzf picker (Enter: read, Alt-Enter: thread, Ctrl-P: preview)
./scripts/mail search -i -q 'from:example.com OR to:example.com'

# Search one or more specific accounts (single alias or comma-separated list)
./scripts/mail search personal,work -q 'from:(shop.example OR store.example) has:attachment larger:5M' --json

# Search offline local archive (a configured IMAP account with the same alias wins;
# --local forces the offline store)
./scripts/mail search archive --subject "conference" --since 2018
./scripts/mail search --local work --subject "conference" --since 2018

# Read and inspect an email (.eml or IMAP message)
./scripts/mail read /path/to/message.eml
./scripts/mail read personal 12345 --folder "[Gmail]/All Mail"   # 12345 = UID from search

# Read the text of the last N messages in one step (newest first)
./scripts/mail latest personal -n 5
./scripts/mail latest personal -n 5 --folder "[Gmail]/All Mail" --json

# Send Markdown draft
./scripts/mail send draft.md --dry-run
./scripts/mail send draft.md

# Reply to an email (reply-all is default; pass --reply-sender to reply to sender only):
# Prefer live IMAP by Message-ID; falls back to ACCOUNT:UID[:FOLDER] or local .eml
./scripts/mail send --reply "<abc@mail.gmail.com>" reply_draft.md
./scripts/mail send --reply "official:<abc@mail.gmail.com>" --reply-sender reply_draft.md
./scripts/mail send --reply "official:35393" reply_draft.md
./scripts/mail send --reply /path/to/parent.eml reply_draft.md

# Preview deletion target set (dry-run)
./scripts/mail delete personal --subject "Spam subject" --dry-run

# Generate Gmail filter XML from a spec (see filters.example.yaml), then import it in Gmail
./scripts/mail filters filters.yaml --out /tmp/filters --print-search
```

---

## AI Agent Integration

AI coding agents working in this repository must follow the instructions in [AGENTS.md](AGENTS.md).
- Search live IMAP first unless slow.
- Never delete emails (use `--dry-run` only).
- Never write ad-hoc Python scripts for email tasks — use `./scripts/mail` or the provided scripts.

---

## Running Tests

Requires [`uv`](https://docs.astral.sh/uv/) and `pandoc` on `PATH`. Sync the dev environment
and run lint (`ruff`), type checks (`ty`, `pyrefly`), and `pytest` with:
```bash
uv sync
./scripts/check
```

---

## AI Use Note

Much of the code, tests, and documentation in this repository was drafted and refined with the assistance of multiple AI models (including DS 4.1 Flash, Claude Opus 5.5, Gemini 4 Neon, and others), under human direction, review, and testing.

---

## License

Copyright (C) 2026 Pranesh Prakash.

This project is licensed under the [GNU General Public License v3.0 or later](COPYING.md) (`GPL-3.0-or-later`).
