# JobScout Direct: MCP server

Lets agents (Claude Code, Claude Desktop, any MCP client) pull the new-PASS
queue and claim roles, with a **code-enforced human approval gate**. The server
only reads and updates the local SQLite store (`backend/direct/direct.db`). It
never submits, fills in or posts an application and never fetches a third-party
page (R1/R2).

Install the optional SDK (kept out of `backend/requirements.txt`):

```
pip install mcp          # or: pip install -r backend/requirements-direct.txt
cd backend && python -m direct mcp          # stdio server
cd backend && python -m direct mcp --check  # list the tools and exit
```

Works with the `mcp` 1.x (`FastMCP`) and 2.x (`MCPServer`) SDKs.

## Client config (placeholders only)

```json
{
  "mcpServers": {
    "jobscout-direct": {
      "command": "python",
      "args": ["-m", "direct", "mcp"],
      "cwd": "<ABSOLUTE_PATH_TO_REPO>/backend",
      "env": { "DIRECT_DB_PATH": "<ABSOLUTE_PATH_TO_DB_FILE>" }
    }
  }
}
```

`DIRECT_DB_PATH` is optional (default `backend/direct/direct.db`). Use the same
value when you run `python -m direct approve` and `sweep`.

## Tools

Every tool returns `{ok, data}` or `{ok: false, error: "<code>: <message>", error_code, data}`.
Lists are compact: default `limit` 20, maximum 100 (clamped), descriptions are
300-character plain-text excerpts with `description_truncated`; use `get_role`
for the full text (20 000 characters, then `description_truncated`). Every role
item carries `status` and `claim` (`by`, `at`, `expires_at`, `active`).

| Tool | Purpose |
|------|---------|
| `list_new_pass(limit, since, min_score, include_claimed=true, offset, sort)` | Open PASS roles, best score first (`sort="newest"` for newest first) |
| `search_roles(query, verdict, company, limit, offset)` | Text search (all words must match title/company/location/description) |
| `get_role(url)` | Full record: description, reasons, claim, `approval_pending` (never a code) |
| `claim_role(url, agent_id, ttl_minutes=120)` | Take a lease on a role (atomic; one winner) |
| `release_role(url, agent_id)` | Give the claim back (owner only) |
| `heartbeat_claim(url, agent_id)` | Refresh the lease |
| `request_approval(url, agent_id, note)` | Mark `awaiting_approval` and leave a note for the human |
| `coverage_report()` | Latest sweep coverage, failures and alarms, degraded components |
| `record_outcome(url, status, approval_code, agent_id)` | Record `applied` (needs the human's code) or `skipped` |

URLs must already exist in the store (`not_found` otherwise). `agent_id` is 1-64
characters from `A-Z a-z 0-9 . _ : @ -`.

## Claims and the TTL

A claim is a lease: `ttl_minutes` defaults to **120** (clamped to 1..1440).
While it is active no other agent can claim the role (`already_claimed`, with
the holder's claim in `data`). After it expires any agent can take it over.
Refresh with `heartbeat_claim` more often than the ttl, especially while
waiting for a human; `lease_lost` means you no longer hold it. Only the holder
can `release_role` (`not_owner` otherwise). The lease length chosen by the
*holder* is honoured: the foundation store takes the ttl from the contender, so
these tools keep the holder's ttl with the claim (`roles.claim_ttl_minutes`; a
legacy `claim_lease:*` kv key from before schema version 2 is still honoured) and
apply it inside one `BEGIN IMMEDIATE` transaction around `store.claim_role`. Closed, applied and
skipped roles cannot be claimed. A holder renewing its own claim while the role
is `awaiting_approval` keeps that status.

## Approval flow

1. Agent: `claim_role` -> prepare -> `request_approval(url, agent_id, note)`
   (status `awaiting_approval`; the response contains no code).
2. Human, in a terminal: `python -m direct approve --list` shows what waits
   (agent, note), then `python -m direct approve <url>` shows the role, asks
   for an interactive confirmation (an actual terminal is required; the
   command refuses to run when stdin/stdout are not a TTY) and prints a
   one-time code like `7K2QF-9XPMA`.
3. The human gives the code to the agent, which calls
   `record_outcome(url, "applied", approval_code, agent_id)`.

The code is valid for **15 minutes**, works once, and only for that exact url.
It is stored as a salted PBKDF2 hash, never in clear. Wrong, expired, reused
and other-role codes are all answered `approval_invalid`; after 5 failures for a
role it is locked (`approval_locked`) until the human mints a new code.
`record_outcome(..., "applied")` without a code is `approval_required`.
`skipped` needs `agent_id` of the claim holder. Releasing a claim revokes any
outstanding code. The agent-facing package has no mint function; a test checks
that no tool or module in it can create a code.

Limits of the guarantee: the gate binds the *recorded* outcome in this store.
In the default single-user setup, whoever has shell access as the same OS user
could still edit the SQLite file. The next section closes that gap.

## Split deployment (the gate holds even against a process that can read the DB)

The four read tools (`list_new_pass`, `search_roles`, `get_role`,
`coverage_report`) open the database through `store.open_db_readonly()`: a
SQLite `mode=ro` connection, so a bug or an injected prompt in a read tool cannot
write, and the connection never creates or migrates the file. Reading is not a
risk for the gate (codes are stored only as salted PBKDF2 hashes); *writing* is.
So the rule is: **whatever the agent can reach must not be able to write the
database file.** Two ways, pick one.

**A. Read-only replica for the agent.** The human side (sweep, scheduler,
`approve`) owns the real database. The agent side gets a read-only server on a
copy:

```
# on the human side, after each sweep (or from cron); a consistent, non-WAL copy
cd backend && python -c "from direct import store; store.snapshot_readonly_copy('/srv/agent/direct-ro.db')"

# agent client config: only the read tools exist, the file is opened mode=ro
{ "command": "python", "args": ["-m", "direct", "mcp"], "cwd": "<ABSOLUTE_PATH_TO_REPO>/backend",
  "env": { "DIRECT_DB_PATH": "/srv/agent/direct-ro.db", "DIRECT_MCP_READ_ONLY": "1" } }
```

With `DIRECT_MCP_READ_ONLY=1` the server registers only the read tools and
answers any other tool with `read_only`. Claims, approval requests and
outcomes are then done by the human, not the agent. Make the copy read-only for
the agent's OS user (`chmod 444`, a read-only mount, or a different owner).

**B. One database, a separate OS user, full tool set.** Create a service user
(for example `jobscout`) that owns `direct.db` and its directory (mode `0750`,
database `0640`, the agent's user NOT in the owner position and without write
permission). Start the MCP server as that user, so only this process can write:

```
{ "command": "sudo", "args": ["-n", "-u", "jobscout", "python", "-m", "direct", "mcp"],
  "cwd": "<ABSOLUTE_PATH_TO_REPO>/backend", "env": { "DIRECT_DB_PATH": "<ABSOLUTE_PATH_TO_DB_FILE>" } }
```

(`sudo` needs a rule that lets the agent's user run exactly that command; a
container or `ssh` to the service account works the same way.) The agent's
shell can then read at most, never set `applied`. The human runs
`python -m direct approve <url>` as the service user (or any user that can
write the file) in a real terminal.

Requirements and limits, stated plainly:

* A read-only connection to a **WAL** database (the default) needs the reader to
  read the database directory and the `-wal`/`-shm` files, and normally to be
  able to create `-shm`. In a directory the reader cannot write to, SQLite
  answers `attempt to write a readonly database`. Use deployment A's
  `snapshot_readonly_copy` there: it is a rollback-journal file, which needs no
  side files. (Both cases were checked.)
* The directory containing the database must be readable by the reading user in
  either deployment; make the copy atomically (the helper replaces the file) so
  a reader never sees a half-written one.
* A copy is a snapshot: refresh it as often as you want fresh data; claims made
  elsewhere are not visible in between.
* A read-only copy of a database created before schema version 2 is read as it
  is (the lease falls back to the legacy kv key); the writer upgrades the real
  database on its next open.
* This protects the stored status and approvals against an agent process; it is
  not a sandbox for arbitrary code, and the human CLI must run where the agent
  cannot reach its terminal.
