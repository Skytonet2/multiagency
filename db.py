"""
MultiAgency Task-Routing Bot — SQLite persistence layer.

One small module owns every query so the handlers in bot.py stay readable.
SQLite is plenty for this workload; the bot processes updates sequentially,
and the one race that matters (two people claiming the last slot) is guarded
by a BEGIN IMMEDIATE transaction in try_claim().
"""

import sqlite3
from datetime import datetime, timezone

import config

# ---------------------------------------------------------------------------
# Connection & schema
# ---------------------------------------------------------------------------

_conn: sqlite3.Connection | None = None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def conn() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        _conn = sqlite3.connect(config.DB_PATH)
        _conn.row_factory = sqlite3.Row
        _conn.execute("PRAGMA journal_mode=WAL")
        _conn.execute("PRAGMA foreign_keys=ON")
    return _conn


SCHEMA = """
CREATE TABLE IF NOT EXISTS contributors (
    user_id     INTEGER PRIMARY KEY,
    username    TEXT,
    first_name  TEXT,
    roles       TEXT NOT NULL DEFAULT '',      -- comma-separated role keys
    joined_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    title       TEXT NOT NULL,
    details     TEXT NOT NULL,                  -- description: what's needed
    role        TEXT NOT NULL,                  -- role key this task targets
    reward      TEXT NOT NULL,
    slots       INTEGER NOT NULL,
    status      TEXT NOT NULL DEFAULT 'open',   -- open | closed | done
    created_by  INTEGER NOT NULL,
    created_at  TEXT NOT NULL,
    source_submission_id INTEGER,               -- set on amplification tasks
    -- Quality & Standards layer:
    deadline    TEXT,                           -- required on new tasks
    refs        TEXT,                           -- reference/inspiration links
    specs       TEXT,                           -- format, dimensions, tone, ...
    assets      TEXT,                           -- provided raw materials
    dod         TEXT,                           -- definition of done checklist
    min_tier    INTEGER NOT NULL DEFAULT 0      -- minimum tier to claim
);

-- Runtime switches admins can flip without redeploying (e.g. tiers on/off).
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS claims (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id     INTEGER NOT NULL REFERENCES tasks(id),
    user_id     INTEGER NOT NULL REFERENCES contributors(user_id),
    status      TEXT NOT NULL DEFAULT 'active', -- active | submitted | accepted
    claimed_at  TEXT NOT NULL,
    UNIQUE (task_id, user_id)
);

CREATE TABLE IF NOT EXISTS submissions (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id      INTEGER NOT NULL REFERENCES tasks(id),
    user_id      INTEGER NOT NULL REFERENCES contributors(user_id),
    content_type TEXT NOT NULL,                 -- link | document | photo | video
    content      TEXT NOT NULL,                 -- URL/text, or Telegram file_id
    file_name    TEXT,
    status       TEXT NOT NULL DEFAULT 'pending', -- pending | accepted | changes_requested
    submitted_at TEXT NOT NULL,
    reviewed_at  TEXT
);

-- Every broadcast copy of a task offer, so slot counts can be edited live.
CREATE TABLE IF NOT EXISTS broadcasts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id     INTEGER NOT NULL REFERENCES tasks(id),
    chat_id     INTEGER NOT NULL,
    message_id  INTEGER NOT NULL
);

-- Agentic layer: task briefs the AI agent drafted and proposed to an admin.
-- Nothing here reaches contributors until an admin approves it, at which
-- point it becomes a normal row in tasks via the usual routing flow.
CREATE TABLE IF NOT EXISTS proposals (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    kind        TEXT NOT NULL,                  -- observe | brief | amplify
    draft       TEXT NOT NULL,                  -- JSON of the drafted fields
    rationale   TEXT,                           -- why the agent thinks it's worth doing
    status      TEXT NOT NULL DEFAULT 'pending',-- pending | approved | discarded
    source_submission_id INTEGER,               -- set on amplification proposals
    created_by  INTEGER,                        -- admin who asked (brief), else NULL
    created_at  TEXT NOT NULL,
    task_id     INTEGER                         -- the task it became, once approved
);
"""


def init() -> None:
    conn().executescript(SCHEMA)
    conn().executescript(ROUTING_SCHEMA)
    _migrate()
    conn().commit()


def _migrate() -> None:
    """Add columns introduced after first deploy to databases that predate them."""
    existing = {r["name"] for r in conn().execute("PRAGMA table_info(tasks)")}
    for column, decl in [
        ("deadline", "TEXT"),
        ("refs", "TEXT"),
        ("specs", "TEXT"),
        ("assets", "TEXT"),
        ("dod", "TEXT"),
        ("min_tier", "INTEGER NOT NULL DEFAULT 0"),
    ]:
        if column not in existing:
            conn().execute(f"ALTER TABLE tasks ADD COLUMN {column} {decl}")


# ---------------------------------------------------------------------------
# Settings (runtime switches)
# ---------------------------------------------------------------------------

def get_setting(key: str, default: str) -> str:
    row = conn().execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(key: str, value: str) -> None:
    conn().execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )
    conn().commit()


# ---------------------------------------------------------------------------
# Contributors
# ---------------------------------------------------------------------------

def upsert_contributor(user_id: int, username: str | None, first_name: str | None) -> None:
    conn().execute(
        """INSERT INTO contributors (user_id, username, first_name, joined_at)
           VALUES (?, ?, ?, ?)
           ON CONFLICT(user_id) DO UPDATE SET username=excluded.username,
                                              first_name=excluded.first_name""",
        (user_id, username, first_name, _now()),
    )
    conn().commit()


def get_contributor(user_id: int) -> sqlite3.Row | None:
    return conn().execute(
        "SELECT * FROM contributors WHERE user_id=?", (user_id,)
    ).fetchone()


def get_roles(user_id: int) -> list[str]:
    row = get_contributor(user_id)
    if not row or not row["roles"]:
        return []
    return row["roles"].split(",")


def set_roles(user_id: int, roles: list[str]) -> None:
    conn().execute(
        "UPDATE contributors SET roles=? WHERE user_id=?", (",".join(roles), user_id)
    )
    conn().commit()


def contributors_with_role(role: str) -> list[sqlite3.Row]:
    """All contributors whose comma-separated roles include `role`."""
    return conn().execute(
        "SELECT * FROM contributors WHERE ','||roles||',' LIKE ?",
        (f"%,{role},%",),
    ).fetchall()


# ---------------------------------------------------------------------------
# Tasks
# ---------------------------------------------------------------------------

def create_task(title: str, details: str, role: str, reward: str, slots: int,
                created_by: int, source_submission_id: int | None = None,
                deadline: str | None = None, refs: str | None = None,
                specs: str | None = None, assets: str | None = None,
                dod: str | None = None, min_tier: int = 0) -> int:
    cur = conn().execute(
        """INSERT INTO tasks (title, details, role, reward, slots, created_by,
                              created_at, source_submission_id, deadline, refs,
                              specs, assets, dod, min_tier)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (title, details, role, reward, slots, created_by, _now(),
         source_submission_id, deadline, refs, specs, assets, dod, min_tier),
    )
    conn().commit()
    return cur.lastrowid


def get_task(task_id: int) -> sqlite3.Row | None:
    return conn().execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()


def set_task_status(task_id: int, status: str) -> None:
    conn().execute("UPDATE tasks SET status=? WHERE id=?", (status, task_id))
    conn().commit()


def list_tasks_with_counts() -> list[sqlite3.Row]:
    """Tasks newest-first with live claim / accepted-submission counts."""
    return conn().execute(
        """SELECT t.*,
                  (SELECT COUNT(*) FROM claims c WHERE c.task_id = t.id) AS claim_count,
                  (SELECT COUNT(*) FROM submissions s
                    WHERE s.task_id = t.id AND s.status = 'pending') AS pending_subs,
                  (SELECT COUNT(*) FROM submissions s
                    WHERE s.task_id = t.id AND s.status = 'accepted') AS accepted_subs
           FROM tasks t ORDER BY t.id DESC LIMIT 30"""
    ).fetchall()


# ---------------------------------------------------------------------------
# Claims
# ---------------------------------------------------------------------------

def claim_count(task_id: int) -> int:
    return conn().execute(
        "SELECT COUNT(*) FROM claims WHERE task_id=?", (task_id,)
    ).fetchone()[0]


def get_claim(task_id: int, user_id: int) -> sqlite3.Row | None:
    return conn().execute(
        "SELECT * FROM claims WHERE task_id=? AND user_id=?", (task_id, user_id)
    ).fetchone()


def try_claim(task_id: int, user_id: int) -> str:
    """
    Atomically claim a slot. Returns one of:
      'ok'      — claim recorded
      'full'    — all slots taken
      'already' — this user already claimed the task
      'closed'  — task is not open any more
    """
    c = conn()
    try:
        c.execute("BEGIN IMMEDIATE")  # take the write lock before checking
        task = c.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if task is None or task["status"] != "open":
            c.execute("ROLLBACK")
            return "closed"
        if c.execute("SELECT 1 FROM claims WHERE task_id=? AND user_id=?",
                     (task_id, user_id)).fetchone():
            c.execute("ROLLBACK")
            return "already"
        taken = c.execute("SELECT COUNT(*) FROM claims WHERE task_id=?",
                          (task_id,)).fetchone()[0]
        if taken >= task["slots"]:
            c.execute("ROLLBACK")
            return "full"
        c.execute(
            "INSERT INTO claims (task_id, user_id, claimed_at) VALUES (?, ?, ?)",
            (task_id, user_id, _now()),
        )
        c.execute("COMMIT")
        return "ok"
    except sqlite3.Error:
        c.execute("ROLLBACK")
        raise


def set_claim_status(task_id: int, user_id: int, status: str) -> None:
    conn().execute(
        "UPDATE claims SET status=? WHERE task_id=? AND user_id=?",
        (status, task_id, user_id),
    )
    conn().commit()


def user_claims(user_id: int) -> list[sqlite3.Row]:
    """A contributor's claims joined with their tasks, newest first."""
    return conn().execute(
        """SELECT c.status AS claim_status, c.claimed_at, t.*
           FROM claims c JOIN tasks t ON t.id = c.task_id
           WHERE c.user_id=? ORDER BY c.id DESC LIMIT 20""",
        (user_id,),
    ).fetchall()


def user_submittable_claims(user_id: int) -> list[sqlite3.Row]:
    """Claims the contributor can currently submit against."""
    return conn().execute(
        """SELECT t.* FROM claims c JOIN tasks t ON t.id = c.task_id
           WHERE c.user_id=? AND c.status='active' AND t.status IN ('open','closed')
           ORDER BY c.id DESC""",
        (user_id,),
    ).fetchall()


# ---------------------------------------------------------------------------
# Submissions
# ---------------------------------------------------------------------------

def create_submission(task_id: int, user_id: int, content_type: str,
                      content: str, file_name: str | None) -> int:
    cur = conn().execute(
        """INSERT INTO submissions (task_id, user_id, content_type, content,
                                    file_name, submitted_at)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (task_id, user_id, content_type, content, file_name, _now()),
    )
    conn().commit()
    return cur.lastrowid


def get_submission(sub_id: int) -> sqlite3.Row | None:
    return conn().execute(
        "SELECT * FROM submissions WHERE id=?", (sub_id,)
    ).fetchone()


def set_submission_status(sub_id: int, status: str) -> None:
    conn().execute(
        "UPDATE submissions SET status=?, reviewed_at=? WHERE id=?",
        (status, _now(), sub_id),
    )
    conn().commit()


def accepted_submission_count(task_id: int) -> int:
    return conn().execute(
        "SELECT COUNT(*) FROM submissions WHERE task_id=? AND status='accepted'",
        (task_id,),
    ).fetchone()[0]


# ---------------------------------------------------------------------------
# Broadcast bookkeeping (so slot counters can be edited live)
# ---------------------------------------------------------------------------

def add_broadcast(task_id: int, chat_id: int, message_id: int) -> None:
    conn().execute(
        "INSERT INTO broadcasts (task_id, chat_id, message_id) VALUES (?, ?, ?)",
        (task_id, chat_id, message_id),
    )
    conn().commit()


def get_broadcasts(task_id: int) -> list[sqlite3.Row]:
    return conn().execute(
        "SELECT * FROM broadcasts WHERE task_id=?", (task_id,)
    ).fetchall()


# ---------------------------------------------------------------------------
# Track record & tiers
# ---------------------------------------------------------------------------
# Reputation is derived live from claims/submissions instead of stored
# counters, so it can never drift out of sync with the actual history.

def contributor_stats(user_id: int) -> dict:
    """Accepted tasks, change requests received, and acceptance rate."""
    accepted = conn().execute(
        "SELECT COUNT(DISTINCT task_id) FROM submissions "
        "WHERE user_id=? AND status='accepted'", (user_id,)
    ).fetchone()[0]
    changes = conn().execute(
        "SELECT COUNT(*) FROM submissions "
        "WHERE user_id=? AND status='changes_requested'", (user_id,)
    ).fetchone()[0]
    reviewed = accepted + changes
    rate = round(100 * accepted / reviewed) if reviewed else None
    return {"accepted": accepted, "changes": changes, "rate": rate}


def accepted_count(user_id: int) -> int:
    return conn().execute(
        "SELECT COUNT(DISTINCT task_id) FROM submissions "
        "WHERE user_id=? AND status='accepted'", (user_id,)
    ).fetchone()[0]


def all_contributors() -> list[sqlite3.Row]:
    return conn().execute(
        "SELECT * FROM contributors ORDER BY joined_at LIMIT 100"
    ).fetchall()


# ---------------------------------------------------------------------------
# Agent proposals (drafted tasks awaiting admin approval)
# ---------------------------------------------------------------------------
import json as _json


def create_proposal(kind: str, draft: dict, rationale: str | None = None,
                    source_submission_id: int | None = None,
                    created_by: int | None = None) -> int:
    cur = conn().execute(
        """INSERT INTO proposals (kind, draft, rationale, source_submission_id,
                                  created_by, created_at)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (kind, _json.dumps(draft), rationale, source_submission_id,
         created_by, _now()),
    )
    conn().commit()
    return cur.lastrowid


def get_proposal(prop_id: int) -> sqlite3.Row | None:
    return conn().execute(
        "SELECT * FROM proposals WHERE id=?", (prop_id,)
    ).fetchone()


def proposal_draft(prop_id: int) -> dict | None:
    row = get_proposal(prop_id)
    return _json.loads(row["draft"]) if row else None


def update_proposal_draft(prop_id: int, draft: dict, rationale: str | None = None) -> None:
    conn().execute(
        "UPDATE proposals SET draft=?, rationale=COALESCE(?, rationale) WHERE id=?",
        (_json.dumps(draft), rationale, prop_id),
    )
    conn().commit()


def resolve_proposal(prop_id: int, status: str, task_id: int | None = None) -> None:
    conn().execute(
        "UPDATE proposals SET status=?, task_id=? WHERE id=?",
        (status, task_id, prop_id),
    )
    conn().commit()


# ---------------------------------------------------------------------------
# Role-aware routing flow (admin posts → @-tag lane → claim w/ proof → assign)
# ---------------------------------------------------------------------------
# An admin-directed lifecycle alongside the slot-based board: tasks are
# announced in the group, claimed with proof of work, and directed to one
# chosen contributor by an admin — the bot never auto-assigns. Kept in its own
# tables so the existing claim/slot flow is untouched. The `contributors`
# table doubles as the who-does-what map (roles == lanes).

ROUTING_SCHEMA = """
CREATE TABLE IF NOT EXISTS routed_tasks (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    description TEXT NOT NULL,
    lane        TEXT NOT NULL,                    -- a config.ROLES key
    status      TEXT NOT NULL DEFAULT 'open',     -- open|claimed|assigned|submitted|done
    assignee    INTEGER,                          -- chosen contributor, once assigned
    created_by  INTEGER NOT NULL,
    created_at  TEXT NOT NULL,
    chat_id     INTEGER,                          -- group it was announced in
    message_id  INTEGER                           -- the announcement message
);

CREATE TABLE IF NOT EXISTS routed_claims (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id    INTEGER NOT NULL REFERENCES routed_tasks(id),
    user_id    INTEGER NOT NULL REFERENCES contributors(user_id),
    proof      TEXT NOT NULL,                     -- link or short note; required
    status     TEXT NOT NULL DEFAULT 'pending',   -- pending|chosen|passed
    created_at TEXT NOT NULL,
    UNIQUE (task_id, user_id)                     -- re-claiming updates the proof
);
"""


def get_contributor_by_username(username: str) -> sqlite3.Row | None:
    uname = (username or "").lstrip("@")
    if not uname:
        return None
    return conn().execute(
        "SELECT * FROM contributors WHERE username=? COLLATE NOCASE", (uname,)
    ).fetchone()


def add_lane(user_id: int, lane: str) -> None:
    """Attach a lane to a contributor's roles (the who-does-what map)."""
    roles = get_roles(user_id)
    if lane not in roles:
        roles.append(lane)
        set_roles(user_id, roles)


def create_routed_task(description: str, lane: str, created_by: int,
                       chat_id: int | None = None) -> int:
    cur = conn().execute(
        "INSERT INTO routed_tasks (description, lane, created_by, created_at, chat_id) "
        "VALUES (?, ?, ?, ?, ?)",
        (description, lane, created_by, _now(), chat_id),
    )
    conn().commit()
    return cur.lastrowid


def get_routed_task(task_id: int) -> sqlite3.Row | None:
    return conn().execute(
        "SELECT * FROM routed_tasks WHERE id=?", (task_id,)
    ).fetchone()


def set_routed_task_announcement(task_id: int, chat_id: int, message_id: int) -> None:
    conn().execute(
        "UPDATE routed_tasks SET chat_id=?, message_id=? WHERE id=?",
        (chat_id, message_id, task_id),
    )
    conn().commit()


def set_routed_task_status(task_id: int, status: str) -> None:
    """Move a routed task along its lifecycle. Hook for submitted/done later."""
    conn().execute("UPDATE routed_tasks SET status=? WHERE id=?", (status, task_id))
    conn().commit()


def upsert_routed_claim(task_id: int, user_id: int, proof: str) -> None:
    conn().execute(
        "INSERT INTO routed_claims (task_id, user_id, proof, created_at) "
        "VALUES (?, ?, ?, ?) "
        "ON CONFLICT(task_id, user_id) DO UPDATE SET proof=excluded.proof, "
        "status='pending', created_at=excluded.created_at",
        (task_id, user_id, proof, _now()),
    )
    conn().commit()


def get_routed_claim(task_id: int, user_id: int) -> sqlite3.Row | None:
    return conn().execute(
        "SELECT * FROM routed_claims WHERE task_id=? AND user_id=?", (task_id, user_id)
    ).fetchone()


def routed_claims_for(task_id: int) -> list[sqlite3.Row]:
    return conn().execute(
        "SELECT rc.*, c.username, c.first_name FROM routed_claims rc "
        "JOIN contributors c ON c.user_id = rc.user_id "
        "WHERE rc.task_id=? ORDER BY rc.id",
        (task_id,),
    ).fetchall()


def assign_routed_task(task_id: int, user_id: int) -> None:
    """Direct a task to one claimant: their claim chosen, the rest passed."""
    c = conn()
    c.execute("UPDATE routed_tasks SET assignee=?, status='assigned' WHERE id=?",
              (user_id, task_id))
    c.execute("UPDATE routed_claims SET status=CASE WHEN user_id=? THEN 'chosen' "
              "ELSE 'passed' END WHERE task_id=?", (user_id, task_id))
    c.commit()
