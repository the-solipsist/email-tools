# Email Access, Search & Sending Toolkit

A command-line and AI-agent-friendly toolkit for searching, inspecting, reading,
sending, and safely managing email across multiple IMAP accounts and local mail
stores (Maildir, `.eml`, mbox).

Built for power users and AI coding assistants (like Antigravity / Claude / OpenCode),
providing battle-tested tools to prevent ad-hoc, fragile email scripts.

---

## Key Features

1. **Unified Front-Door CLI (`./scripts/mail` / `mail_cli.py`)**:
   - `mail routing` — view account roles and service mappings.
   - `mail accounts` — inspect configured accounts and local stores (passwords redacted).
   - `mail search` — search live IMAP accounts or offline local stores.
   - `mail read` — inspect `.eml` files or live IMAP messages as clean text, HTML, or JSON.
   - `mail latest` — read the text of the last N messages in one step (newest first).
   - `mail send` — draft in Markdown or raw HTML; sends HTML + plain text with threading.
   - `mail delete` — preview deletions with `--dry-run`; mutating deletion requires human PIN.

2. **Search Strategy (IMAP First)**:
   - **Unless IMAP search is slow, live IMAP search is generally preferred.**
     Live IMAP provides real-time access to the newest messages, folders, and read states.
   - Offline local stores (`maildir_search.py`) are used for large historical archives,
     offline work, or when remote IMAP connections are slow.

3. **Markdown/HTML Email Sending (`send-mail` / `smtp_send.py`)**:
   - Write emails in Markdown (or raw HTML: `.html` file or `--html`) with RFC 822 headers or YAML frontmatter.
   - Automatically compiles to `multipart/alternative` (clean plain text + styled HTML via pandoc).
   - Full support for `--reply` and `--reply-all` with RFC 822 threading headers (`In-Reply-To`, `References`) and quotation blocks.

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

## Getting Started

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
Secrets set up before the switch to scrypt still work, but you are prompted to re-run
`--setup-secret` to upgrade them.

---

## Tooling & Workflows

### Unified CLI
```bash
# View topic routing and account roles
./scripts/mail routing

# List configured accounts (credentials redacted)
./scripts/mail accounts

# Search live IMAP
./scripts/mail search personal --subject "receipt" --since 2024-01-01 --json

# Search with full Gmail syntax (from:, has:attachment, larger:10M, label:, list:, OR, ...)
./scripts/mail search personal -q 'from:(amazon.in OR flipkart.com) has:attachment larger:5M' \
  --folder "[Gmail]/All Mail" --json

# Search offline local archive (a configured IMAP account with the same alias wins;
# --local forces the offline store)
./scripts/mail search zimbra --subject "conference" --since 2018
./scripts/mail search --local cis --subject "conference" --since 2018

# Read and inspect an email (.eml or IMAP message)
./scripts/mail read /path/to/message.eml
./scripts/mail read personal 12345 --folder INBOX   # 12345 = UID from search

# Read the text of the last N messages in one step (newest first)
./scripts/mail latest personal -n 5
./scripts/mail latest personal -n 5 --folder "[Gmail]/All Mail" --json

# Send Markdown draft
./scripts/mail send draft.md --dry-run
./scripts/mail send draft.md

# Reply to an email: parent is a .eml, or a live message as ACCOUNT:UID[:FOLDER]
./scripts/mail send --reply /path/to/parent.eml reply_draft.md
./scripts/mail send --reply "official:35393:[Gmail]/All Mail" reply_draft.md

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

Requires Python 3.12+, PyYAML, and `pandoc` on `PATH`. Run lint, type checks
(`ty`/`pyrefly` if installed), and the test suite with:
```bash
./scripts/check
```
