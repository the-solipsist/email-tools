# Email Routing & Topic Directory (Example)

Copy this file to `routing.md` to document your account roles, services, and topic mappings.

---

## Core Account Roles
- **Official (Default)**: `official@example.com` (alias: `official`)
- **Personal (Default)**: `personal@example.com` (alias: `personal`)
- **Work (Default)**: `work@example.com` (alias: `work`)

## Search Strategy: Live IMAP vs Local Stores
- **Unless IMAP search is slow, live IMAP search should generally be preferred.**
  Live IMAP reflects up-to-the-minute status, unread states, and current folders, whereas local mirrors lag behind real-time.
  Use offline local stores for large bulk historical queries, offline environments, or if remote IMAP queries are slow.

---

## Quick Reference: Services & Transactions

| Topic / Service | Target Account(s) | Notes |
|---|---|---|
| **E-commerce / Shopping** | `personal@example.com` | Receipts, invoices, order confirmations |
| **Banking & Finance** | `official@example.com` | Bank statements, tax forms, official records |
| **Work Projects** | `work@example.com` | Work correspondence, calendar invites |
