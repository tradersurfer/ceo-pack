"""Persistent task registry and lifecycle management (v0.5.0).

Pure stdlib + sqlite3. No network, no external deps.
Schema: tasks, task_history, task_dependencies, task_runs,
approval_tokens, gate_audit, tool_intents (v2, Type 1 gate).
"""

import hashlib
import hmac
import json
import os
import logging
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

DB_NAME = "ceo_pack_tasks.db"
# Registry schema version. v2 adds the Type 1 gate tables (approval_tokens,
# gate_audit, tool_intents) and the action_tool / action_args_hash columns
# on tasks. Migrations are additive only; see _migrate().
SCHEMA_VERSION = 8

SCHEMA = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER PRIMARY KEY
);

CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,                 -- UUID
    run_id TEXT NOT NULL,                -- UUID, groups tasks in an orchestration run
    task_key TEXT,                       -- optional idempotency key from caller
    seat TEXT NOT NULL,                  -- canonical seat: CEO, CFO, COO, CTO, CMO, CLO, Chief of Staff, CRO
    title TEXT NOT NULL,                 -- human-readable task title
    description TEXT,                    -- detailed description
    status TEXT NOT NULL DEFAULT 'proposed',  -- proposed | approved | assigned | running | blocked | completed | verified | failed | rejected
    priority INTEGER DEFAULT 0,          -- higher = more urgent
    owner TEXT,                          -- profile name or Hermes profile id bound to the seat
    model_route TEXT,                    -- model_map option name or profile_routes profile name
    due_date TEXT,                       -- ISO date YYYY-MM-DD
    created_at TEXT NOT NULL,            -- ISO datetime
    updated_at TEXT NOT NULL,            -- ISO datetime
    started_at TEXT,                     -- ISO datetime when moved to running
    completed_at TEXT,                   -- ISO datetime when completed/verified
    approved_at TEXT,                    -- ISO datetime when approved
    approved_by TEXT,                    -- who approved (owner/human)
    approval_required BOOLEAN DEFAULT 0, -- Type 1 gate
    risk_flags TEXT,                     -- JSON array of risk flags
    result_json TEXT,                    -- JSON string of tool result
    error_json TEXT,                     -- JSON string of error if failed
    retry_count INTEGER DEFAULT 0,
    max_retries INTEGER DEFAULT 1,
    parent_task_id TEXT,                 -- for subtasks
    metadata TEXT,                       -- JSON for extensible fields
    action_tool TEXT,                    -- exact host tool the task will execute (Type 1 gate, Stage 1)
    action_args_hash TEXT,               -- SHA-256 hex of the canonical arguments
    action_preview TEXT                  -- v3: redacted canonical rendering shown to the owner at approval (secrets masked)
);

CREATE INDEX IF NOT EXISTS idx_tasks_run_id ON tasks(run_id);
CREATE INDEX IF NOT EXISTS idx_tasks_seat ON tasks(seat);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
CREATE INDEX IF NOT EXISTS idx_tasks_task_key ON tasks(task_key);

CREATE TABLE IF NOT EXISTS task_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    from_status TEXT,
    to_status TEXT NOT NULL,
    actor TEXT,                          -- who/what caused the transition
    note TEXT,
    at TEXT NOT NULL,                    -- ISO datetime
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_history_task_id ON task_history(task_id);
CREATE INDEX IF NOT EXISTS idx_history_at ON task_history(at);

CREATE TABLE IF NOT EXISTS task_dependencies (
    task_id TEXT NOT NULL,               -- the dependent task
    depends_on_task_id TEXT NOT NULL,    -- the prerequisite task
    PRIMARY KEY (task_id, depends_on_task_id),
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE,
    FOREIGN KEY (depends_on_task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS task_runs (
    run_id TEXT PRIMARY KEY,             -- UUID
    goal TEXT NOT NULL,                  -- the orchestration goal
    head_seat TEXT NOT NULL,             -- seat that owns the run
    model_key TEXT,                      -- model choice key
    status TEXT NOT NULL DEFAULT 'planned',  -- planned | running | completed | failed | blocked
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    completed_at TEXT,
    plan_json TEXT                       -- full plan from plan_tool_calls
);

-- Type 1 approval gate (Stage 1, warn/observe only). Argument VALUES are
-- never stored here — only SHA-256 hashes of the canonical arguments.
CREATE TABLE IF NOT EXISTS approval_tokens (
    token_id TEXT PRIMARY KEY,           -- UUID, one-time approval ticket
    task_id TEXT NOT NULL,               -- ceo-pack task this approval belongs to
    tool_name TEXT NOT NULL,             -- exact host tool covered
    args_hash TEXT NOT NULL,             -- SHA-256 hex of canonical arguments
    approved_by TEXT NOT NULL,           -- who approved (stored as given)
    approved_at TEXT NOT NULL,           -- ISO datetime of minting
    expires_at TEXT NOT NULL,            -- ISO datetime; token dead after this
    used_at TEXT,                        -- ISO datetime of the single use, NULL until used
    status TEXT NOT NULL DEFAULT 'live', -- live | used | expired | revoked
    minted_via TEXT NOT NULL,            -- "slash", "dashboard" (or "chat" on old rows)
    bound_session TEXT,                  -- v4: host session of the first matched use
    first_matched_at TEXT,               -- v4: ISO datetime of the first matched use
    signature TEXT,                      -- v5: HMAC-SHA256 of the approval fields (ticket.key)
    passkey_cred TEXT,                   -- v7: passkey credential id that signed this approval, else NULL
    passkey_payload TEXT,                -- v7: the exact approval fields the passkey signed (JSON)
    passkey_proof TEXT                   -- v7: the WebAuthn assertion over that payload (JSON, base64url)
);

CREATE INDEX IF NOT EXISTS idx_tokens_tool_hash ON approval_tokens(tool_name, args_hash);
CREATE INDEX IF NOT EXISTS idx_tokens_task ON approval_tokens(task_id);

CREATE TABLE IF NOT EXISTS gate_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,                    -- ISO datetime of the decision
    decision TEXT NOT NULL,              -- allowed | blocked | would_block | would_allow | observed | token_minted | token_revoked | hook_error
    tool_name TEXT,                      -- tool that was called (NULL for mint/revoke events)
    args_hash TEXT,                      -- SHA-256 of canonical args; never the args themselves
    task_id TEXT,                        -- from the matched token, else NULL
    token_id TEXT,                       -- token that authorized the call, else NULL
    approved_by TEXT,                    -- from the token, else NULL
    actor TEXT,                          -- "gate" for hook decisions; approver for mint/revoke events
    session_id TEXT,                     -- host session id from hook kwargs, when present
    reason TEXT,                         -- token_match | no_token | token_expired | token_used | token_revoked | modified_arguments | registry_unavailable | hook_error | uncertain_classification | unflagged_effect_tool | unflagged_unknown_tool
    mode TEXT NOT NULL,                  -- enforcement mode live at decision time ("warn" in Stage 1)
    args_preview TEXT,                   -- v3: redacted preview for would_block / observed rows (secrets masked)
    passkey TEXT                         -- v7: for ticket matches, ok | none | invalid (owner passkey signature)
);

CREATE INDEX IF NOT EXISTS idx_audit_at ON gate_audit(at);

-- v7 (Stage 2): owner passkeys. Public keys only; the private keys never
-- leave the owner's devices. Every passkey after the first is endorsed by
-- an already trusted one (a WebAuthn assertion over the new key).
CREATE TABLE IF NOT EXISTS passkeys (
    credential_id TEXT PRIMARY KEY,      -- base64url credential id
    public_x TEXT NOT NULL,              -- P-256 public key, 64 hex chars
    public_y TEXT NOT NULL,
    rp_id TEXT NOT NULL,                 -- host the passkey belongs to (e.g. localhost)
    origin TEXT NOT NULL,                -- dashboard origin it was made on
    label TEXT,                          -- owner's name for it ("MacBook Touch ID")
    created_at TEXT NOT NULL,
    last_used_at TEXT,
    sign_count INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'active', -- active | removed
    endorsed_by TEXT,                    -- credential id that endorsed this one (NULL for the first)
    endorsement TEXT,                    -- JSON {payload, response} of that endorsement
    removed_at TEXT,
    removal TEXT                         -- JSON {payload, response} of the signed removal
);

-- v8 (Stage 2, part 2): gate settings the owner signed with a passkey.
-- Append-only; the highest valid seq per kind wins, so an old record put
-- back in never beats a newer one.
CREATE TABLE IF NOT EXISTS gate_settings (
    seq INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,                  -- mode | allow
    payload TEXT NOT NULL,               -- JSON the passkey signed (kind, value, seq, ...)
    credential_id TEXT NOT NULL,
    proof TEXT NOT NULL,                 -- the WebAuthn assertion (JSON, base64url)
    created_at TEXT NOT NULL
);

-- v7: one-time WebAuthn challenges (registration, endorsement, approval,
-- removal, gate settings). The challenge is SHA-256 of payload's canonical JSON.
CREATE TABLE IF NOT EXISTS passkey_challenges (
    challenge_id TEXT PRIMARY KEY,
    purpose TEXT NOT NULL,               -- register | endorse | approve | remove | gate_setting
    payload TEXT NOT NULL,               -- JSON the passkey will sign
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    used_at TEXT
);

-- Host-observed results (security review #21). Written by post_tool_call
-- only when a call matches a task's recorded action (tool + args hash).
-- Hashes and a status word only, never argument or result values.
CREATE TABLE IF NOT EXISTS tool_observations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    task_id TEXT NOT NULL,
    tool_name TEXT NOT NULL,
    args_hash TEXT NOT NULL,
    session_id TEXT,
    status TEXT NOT NULL                 -- success | error | blocked | needs_approval | unknown
);

CREATE INDEX IF NOT EXISTS idx_obs_task ON tool_observations(task_id);

CREATE TABLE IF NOT EXISTS tool_intents (
    intent_id TEXT PRIMARY KEY,          -- UUID
    task_id TEXT NOT NULL,               -- ceo-pack task
    tool_name TEXT NOT NULL,
    args_hash TEXT NOT NULL,             -- SHA-256 hex of canonical arguments
    created_at TEXT NOT NULL,            -- ISO datetime
    session_id TEXT                      -- host session id, when present
);

CREATE INDEX IF NOT EXISTS idx_intents_tool_hash ON tool_intents(tool_name, args_hash);

-- v6 (v0.7 phase 1): cards CEO Pack handed to Hermes Kanban. Written only
-- from what the host reports: a kanban_create call it observed (post_tool_call)
-- and Hermes' kanban lifecycle hooks. Ids and status words only.
CREATE TABLE IF NOT EXISTS kanban_links (
    kanban_task_id TEXT PRIMARY KEY,     -- Hermes Kanban task id
    board TEXT,                          -- Hermes board slug (default board when NULL)
    ceo_task_id TEXT,                    -- CEO Pack task (NULL for the run's brief card)
    run_id TEXT,                         -- CEO Pack run
    kind TEXT NOT NULL,                  -- task | brief
    assignee TEXT,                       -- Hermes profile the card is assigned to
    status TEXT NOT NULL,                -- created | running | blocked | done | archived
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_kanban_ceo_task ON kanban_links(ceo_task_id);
CREATE INDEX IF NOT EXISTS idx_kanban_run ON kanban_links(run_id);

-- v0.7.2: the exact Kanban card (title, worker instructions, profile, order)
-- the owner confirmed, as a hash per card. Written only by the owner surfaces
-- (/goal-confirm, /board-confirm, the dashboard). It records an assignment and
-- nothing else: no ticket, no approval. A new table only, so schema_version stays.
CREATE TABLE IF NOT EXISTS board_confirmations (
    card_key TEXT PRIMARY KEY,           -- the card's idempotency key
    run_id TEXT NOT NULL,
    digest TEXT NOT NULL,                -- SHA-256 of the card as shown to the owner
    confirmed_by TEXT NOT NULL,
    confirmed_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_board_confirmations_run ON board_confirmations(run_id);

-- v0.8.0: the decision log. Before this, ceo_decision_log answered
-- "recorded" and nothing was kept. A row's words never change once written;
-- only the owner's answer is added. A new table only, so schema_version stays.
CREATE TABLE IF NOT EXISTS decisions (
    id TEXT PRIMARY KEY,                 -- UUID
    seat TEXT NOT NULL,                  -- seat it belongs to (the head seat by default)
    run_id TEXT,                         -- CEO Pack run it came from, if any
    decision TEXT NOT NULL,              -- what was being decided (redacted)
    chosen TEXT NOT NULL,                -- the option picked (redacted)
    options TEXT NOT NULL,               -- JSON array of the options considered (redacted)
    reason TEXT,
    risk_flags TEXT NOT NULL,            -- JSON array: why it needs the owner, if it does
    state TEXT NOT NULL,                 -- recorded | awaiting_owner | confirmed | declined
    review_on TEXT,                      -- ISO date to look at it again
    recorded_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    answered_by TEXT,                    -- owner surface that answered
    answered_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_decisions_created ON decisions(created_at);

-- v0.8.0: runs someone asked to put on the board whose cards the owner hasn't
-- confirmed yet, so the dashboard can show them. A note, never a permission:
-- what still needs confirming is worked out from the cards each time.
CREATE TABLE IF NOT EXISTS board_requests (
    run_id TEXT PRIMARY KEY,
    board TEXT,
    asked_at TEXT NOT NULL
);
"""

def _hermes_home() -> Path:
    """Active profile's Hermes home (the default home of the registry)."""
    try:
        from hermes_constants import get_hermes_home
        return Path(get_hermes_home())
    except Exception:
        import os
        return Path(os.environ.get("HERMES_HOME") or (Path.home() / ".hermes"))


ORG_STATE_FILE = "ceo_pack_org.json"          # org_state.FILE_NAME
SEAT_BINDINGS_FILE = "ceo_pack_seat_profiles.json"  # seat_profiles.FILE_NAME


def _root_home() -> Path:
    """The ROOT Hermes home (shared by every profile on the machine).

    Uses Hermes' own resolver when available (it also handles Docker and
    custom HERMES_HOME deployments); otherwise a profile home
    ``<root>/profiles/<name>`` maps back to ``<root>``.
    """
    try:
        from hermes_constants import get_default_hermes_root
        return Path(get_default_hermes_root())
    except Exception:
        pass
    home = _hermes_home()
    if home.parent.name == "profiles":
        return home.parent.parent
    return home


def shared_dir() -> Path:
    """The shared org folder in the root home (one-profile-per-seat mode)."""
    return _root_home() / "plugins" / "ceo-pack"


def profile_dir() -> Path:
    """This profile's own CEO Pack folder (the default)."""
    return _hermes_home() / "plugins" / "ceo-pack"


def shared_registry_on() -> bool:
    """True only after the owner picked "one profile per seat".

    That choice is recorded in the root home's org file, so every seat
    profile finds the same board. v0.6.0 builds that linked seats before the
    mode existed count as that choice too. Anything else (single mode, not
    chosen yet, unreadable file) keeps each profile on its own registry.
    """
    base = shared_dir()
    try:
        data = json.loads((base / ORG_STATE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    if isinstance(data, dict) and data.get("mode") in ("seats", "single"):
        return data.get("mode") == "seats"
    try:
        bindings = json.loads((base / SEAT_BINDINGS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return bool(isinstance(bindings, dict) and bindings.get("bindings"))


def org_home() -> Path:
    """Where the registry lives: the active profile's Hermes home by default.

    Only after the owner picks "one profile per seat" does it move to the
    root home, shared by every seat profile, so a seat running in its own
    profile lands on the same board (see :func:`enable_shared_registry`).
    """
    return _root_home() if shared_registry_on() else _hermes_home()


def enable_shared_registry() -> Optional[Path]:
    """The owner picked "one profile per seat": seed the shared registry.

    Copies this profile's registry (and its roster snapshot and seat map)
    into the root home's shared folder, once. Never overwrites anything
    already there, never touches the source. Returns the source folder when
    something was copied, else None. Recording the choice is the caller's
    job (org_state.set_mode).
    """
    src, dst = profile_dir(), shared_dir()
    try:
        if src.resolve() == dst.resolve() or not src.is_dir():
            return None
    except OSError:
        return None
    copied = False
    try:
        dst.mkdir(parents=True, exist_ok=True)
        db_src, db_dst = src / DB_NAME, dst / DB_NAME
        if db_src.is_file() and not db_dst.exists():
            # SQLite's own backup API: a consistent copy even with WAL.
            with sqlite3.connect(db_src) as a, sqlite3.connect(db_dst) as b:
                a.backup(b)
            copied = True
        import shutil
        for name in ("ceo_pack_roster.json", SEAT_BINDINGS_FILE):
            if (src / name).is_file() and not (dst / name).exists():
                shutil.copy2(src / name, dst / name)
                copied = True
    except Exception:
        logger.warning("CEO Pack: could not seed the shared registry", exc_info=True)
    return src if copied else None


def default_db_path() -> Path:
    return org_home() / "plugins" / "ceo-pack" / DB_NAME


def _resolve_db_path(custom_path: Optional[str] = None) -> Path:
    if custom_path:
        return Path(custom_path)
    # Allow env override
    import os
    env_path = os.environ.get("CEO_PACK_TASK_DB")
    if env_path:
        return Path(env_path)
    return default_db_path()


@contextmanager
def _connect(db_path: Optional[str] = None, immediate: bool = False):
    """Open the registry. ``immediate=True`` starts the transaction with
    BEGIN IMMEDIATE *before* the caller's first read.

    Python's sqlite3 only issues BEGIN before the first DML statement, so a
    SELECT-then-UPDATE without ``immediate`` reads outside the write
    transaction: two processes (agent + dashboard, or two seat profiles)
    can both read the old state and both write. Every read-decide-write
    path (lifecycle transitions, assign, approve) must use immediate=True.
    """
    path = _resolve_db_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # WAL + a real busy timeout: the agent process and the dashboard
    # web-server process both write this DB now (dashboard POST routes).
    # WAL lets readers proceed while a writer holds the DB; the timeout
    # turns a still-contended write into a quick, catchable error instead
    # of an indefinite hang.
    conn = sqlite3.connect(path, timeout=10.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode=WAL")
        _owner_only(path)
        if immediate:
            conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@contextmanager
def state_lock(path: Path):
    """Advisory lock around a state file's read-modify-write (review #29),
    shared by the agent and dashboard processes and every seat profile.
    fcntl on POSIX, msvcrt on Windows; degrades to no lock elsewhere."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(str(path) + ".lock", "a+")
    locked = None
    try:
        try:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            locked = "fcntl"
        except ImportError:
            try:
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
                locked = "msvcrt"
            except Exception:
                locked = None
        yield
    finally:
        try:
            if locked == "fcntl":
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            elif locked == "msvcrt":
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        finally:
            fh.close()


def atomic_write_json(path: Path, data: Any) -> None:
    """Write JSON through a uniquely named temp file in the same directory,
    then replace — two writers never share a temp file (review #29)."""
    import os
    import tempfile
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _owner_only(path: Path) -> None:
    """Registry files readable by the owner's user only (review #24): the
    registry holds task text, chat titles and approval tickets. POSIX
    only; best-effort, never raises."""
    import os
    if os.name != "posix":
        return
    for p in (path, Path(str(path) + "-wal"), Path(str(path) + "-shm")):
        try:
            if p.exists() and (p.stat().st_mode & 0o077):
                os.chmod(p, 0o600)
        except OSError:
            pass


def _migrate(conn: sqlite3.Connection) -> None:
    """Additive migrations for registries created by an older plugin.
    Fresh DBs already match SCHEMA; this only upgrades existing ones.
    Never drops or rewrites anything."""
    row = conn.execute("SELECT version FROM schema_version LIMIT 1").fetchone()
    version = row[0] if row else 0
    if version < 2:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(tasks)").fetchall()}
        if "action_tool" not in cols:
            conn.execute("ALTER TABLE tasks ADD COLUMN action_tool TEXT")
        if "action_args_hash" not in cols:
            conn.execute("ALTER TABLE tasks ADD COLUMN action_args_hash TEXT")
        # Exactly one version row: delete + insert, never UPDATE — an
        # old registry upgraded by an earlier init_db shape could hold
        # two rows, and UPDATE would collide on the PRIMARY KEY.
        conn.execute("DELETE FROM schema_version")
        conn.execute("INSERT INTO schema_version (version) VALUES (2)")
        version = 2
    if version < 3:
        # v3 (security review #16 / #23): redacted previews so the owner
        # approves and audits a rendering of the action, not a hash.
        cols = {r[1] for r in conn.execute("PRAGMA table_info(tasks)").fetchall()}
        if "action_preview" not in cols:
            conn.execute("ALTER TABLE tasks ADD COLUMN action_preview TEXT")
        cols = {r[1] for r in conn.execute("PRAGMA table_info(gate_audit)").fetchall()}
        if "args_preview" not in cols:
            conn.execute("ALTER TABLE gate_audit ADD COLUMN args_preview TEXT")
        conn.execute("DELETE FROM schema_version")
        conn.execute("INSERT INTO schema_version (version) VALUES (3)")
        version = 3
    if version < 4:
        # v4 (security review #19): tickets bind to the session of their
        # first matched use; consume_token is the Stage 2 single-use step.
        cols = {r[1] for r in conn.execute("PRAGMA table_info(approval_tokens)").fetchall()}
        if "bound_session" not in cols:
            conn.execute("ALTER TABLE approval_tokens ADD COLUMN bound_session TEXT")
        if "first_matched_at" not in cols:
            conn.execute("ALTER TABLE approval_tokens ADD COLUMN first_matched_at TEXT")
        conn.execute("DELETE FROM schema_version")
        conn.execute("INSERT INTO schema_version (version) VALUES (4)")
        version = 4
    if version < 5:
        # v5 (security review #14, partial): tickets carry an HMAC over
        # their approval fields. Existing rows stay unsigned and so never
        # authorize again (they expire within TOKEN_TTL_MINUTES anyway);
        # they are NOT signed here, which would bless a row forged earlier.
        cols = {r[1] for r in conn.execute("PRAGMA table_info(approval_tokens)").fetchall()}
        if "signature" not in cols:
            conn.execute("ALTER TABLE approval_tokens ADD COLUMN signature TEXT")
        conn.execute("DELETE FROM schema_version")
        conn.execute("INSERT INTO schema_version (version) VALUES (5)")
        version = 5
    if version < 6:
        # v6 (v0.7 phase 1): kanban_links is created by SCHEMA above
        # (CREATE TABLE IF NOT EXISTS); nothing existing changes.
        conn.execute("DELETE FROM schema_version")
        conn.execute("INSERT INTO schema_version (version) VALUES (6)")
        version = 6
    if version < 7:
        # v7 (Stage 2, passkeys): passkeys and passkey_challenges come from
        # SCHEMA; tickets and audit rows gain passkey columns. Existing
        # tickets stay HMAC-only (passkey "none").
        cols = {r[1] for r in conn.execute("PRAGMA table_info(approval_tokens)").fetchall()}
        for col in ("passkey_cred", "passkey_payload", "passkey_proof"):
            if col not in cols:
                conn.execute("ALTER TABLE approval_tokens ADD COLUMN %s TEXT" % col)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(gate_audit)").fetchall()}
        if "passkey" not in cols:
            conn.execute("ALTER TABLE gate_audit ADD COLUMN passkey TEXT")
        conn.execute("DELETE FROM schema_version")
        conn.execute("INSERT INTO schema_version (version) VALUES (7)")
        version = 7
    if version < 8:
        # v8 (Stage 2, part 2): gate_settings comes from SCHEMA above.
        conn.execute("DELETE FROM schema_version")
        conn.execute("INSERT INTO schema_version (version) VALUES (8)")


def _ensure_unique_keys(conn: sqlite3.Connection) -> None:
    """Review #28: one task per (run_id, task_key) and one task per chat
    session. An old registry that already holds duplicates keeps working
    (the index is skipped and the app-level checks still apply)."""
    for sql in (
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_tasks_run_key ON tasks(run_id, task_key) WHERE task_key IS NOT NULL",
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_tasks_chat_key ON tasks(task_key) WHERE task_key LIKE 'chat:%'",
    ):
        try:
            conn.execute(sql)
        except sqlite3.IntegrityError:
            logger.warning("CEO Pack: duplicate task keys in the registry; unique index skipped")


def init_db(db_path: Optional[str] = None) -> None:
    """Initialize the task database. Idempotent."""
    with _connect(db_path) as conn:
        conn.executescript(SCHEMA)
        # Ensure exactly one schema_version row exists; the migration
        # below upgrades it in place. Do NOT INSERT OR IGNORE the new
        # version here: on an old registry that would leave two rows
        # (old + new) and break the upgrade with a UNIQUE constraint
        # failure.
        row = conn.execute("SELECT COUNT(*) FROM schema_version").fetchone()
        if row[0] == 0:
            conn.execute(
                "INSERT INTO schema_version (version) VALUES (?)",
                (SCHEMA_VERSION,)
            )
        _migrate(conn)
        _ensure_unique_keys(conn)


# ---------- Task Runs ----------

def _redact(text):
    """Mask secret-looking substrings in free text before it is stored
    (review #24). Every write path — chat tools, dashboard, chat bar —
    goes through the registry functions that call this."""
    if not isinstance(text, str) or not text:
        return text
    try:
        try:
            from . import orchestration as o
        except ImportError:
            import orchestration as o
        return o.redact_secrets(text)[0]
    except Exception:
        return text


def create_task_run(
    goal: str,
    head_seat: str,
    model_key: str = "free_default",
    db_path: Optional[str] = None
) -> str:
    """Create a new orchestration run. Returns run_id."""
    with _connect(db_path) as conn:
        return _insert_run_conn(conn, goal, head_seat, model_key)


def get_task_run(run_id: str, db_path: Optional[str] = None) -> Optional[dict]:
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM task_runs WHERE run_id = ?", (run_id,)
        ).fetchone()
    return dict(row) if row else None


def update_task_run_status(run_id: str, status: str, db_path: Optional[str] = None) -> bool:
    now = datetime.now(timezone.utc).isoformat()
    completed_at = now if status in ("completed", "failed", "blocked") else None
    with _connect(db_path) as conn:
        if completed_at:
            conn.execute(
                "UPDATE task_runs SET status = ?, updated_at = ?, completed_at = ? WHERE run_id = ?",
                (status, now, completed_at, run_id)
            )
        else:
            conn.execute(
                "UPDATE task_runs SET status = ?, updated_at = ? WHERE run_id = ?",
                (status, now, run_id)
            )
        return conn.total_changes > 0


def run_progress(run: dict, statuses: list) -> dict:
    """Where a run stands, worked out from its tasks' statuses. The stored
    status is only what the run was opened with: nothing advances it, so a
    finished run used to read "planned" for good. Drafts, discarded goals and
    runs with no tasks keep the stored word.

    ``running`` covers a run that is part done with the rest still waiting;
    ``closed`` is a run whose every task was rejected."""
    n = {}
    for s in statuses:
        n[s] = n.get(s, 0) + 1
    done = n.get("completed", 0) + n.get("verified", 0)
    total = len(statuses) - n.get("rejected", 0)
    stored = run.get("status")
    if stored in (GOAL_DRAFT, GOAL_DISCARDED) or not statuses:
        status = stored
    elif not total:
        status = "closed"
    elif done == total:
        status = "completed"
    elif n.get("running"):
        status = "running"
    elif n.get("blocked") or n.get("failed"):
        status = "blocked"
    else:
        status = "running" if done else "planned"
    return {"status": status, "done": done, "total": total,
            "percent": int(100 * done / total) if total else None}


def run_finished_at(run_tasks: list) -> Optional[str]:
    """When a run's last task was finished (its tasks are all done)."""
    return max((t.get("completed_at") or t.get("updated_at") or "" for t in run_tasks
                if t.get("status") in ("completed", "verified")), default=None)


def set_task_run_plan(run_id: str, plan_json: str, db_path: Optional[str] = None) -> bool:
    with _connect(db_path) as conn:
        conn.execute(
            "UPDATE task_runs SET plan_json = ?, updated_at = ? WHERE run_id = ?",
            (plan_json, datetime.now(timezone.utc).isoformat(), run_id)
        )
        return conn.total_changes > 0


# ---------- Goal intake (v0.7 phase 2) ----------
# A goal becomes registry work only after the owner confirms a breakdown.
# The model drafts it (ceo_goal_draft): a run in status 'draft' whose
# plan_json holds the items, and no tasks, so nothing can be assigned,
# put on the board or run. The owner confirms the exact breakdown they
# were shown (/goal-confirm or the dashboard, with its confirm code); then
# every task and dependency is written in one transaction, and Type 2
# tasks are assigned to their seat's profile, ready for /ceo-board.

GOAL_MAX_ITEMS = 20
GOAL_DRAFT = "draft"
GOAL_DISCARDED = "discarded"


def create_goal_draft(goal: str, head_seat: str, items: list, model_key: str = "free_default",
                      db_path: Optional[str] = None) -> str:
    """Store a validated breakdown as a draft run. ``items`` come from
    ceo_goal_draft, already checked: each has seat, title, description,
    due_date, depends_on (1-based numbers of earlier items) and
    approval_required. Text is stored redacted. Returns the run id."""
    if not isinstance(items, list) or not 1 <= len(items) <= GOAL_MAX_ITEMS:
        raise ValueError("a goal draft needs 1-%d items" % GOAL_MAX_ITEMS)
    clean = []
    for n, it in enumerate(items, start=1):
        deps = sorted({int(d) for d in (it.get("depends_on") or [])})
        if any(d < 1 or d >= n for d in deps):
            raise ValueError("item %d may only depend on earlier items" % n)
        clean.append({
            "n": n,
            "seat": it["seat"],
            "title": _redact(it["title"]),
            "description": _redact(it.get("description") or ""),
            "due_date": it.get("due_date") or None,
            "depends_on": deps,
            "approval_required": bool(it.get("approval_required")),
            "risk_flags": list(it.get("risk_flags") or []),
        })
    plan = json.dumps({"kind": "goal_draft", "version": 1, "items": clean}, sort_keys=True)
    with _connect(db_path, immediate=True) as conn:
        run_id = _insert_run_conn(conn, goal, head_seat, model_key, status=GOAL_DRAFT)
        conn.execute("UPDATE task_runs SET plan_json = ? WHERE run_id = ?", (plan, run_id))
    return run_id


def goal_draft(run: Optional[dict]) -> Optional[dict]:
    """The stored breakdown of a draft run (or None if it is not one)."""
    if not run or not run.get("plan_json"):
        return None
    try:
        plan = json.loads(run["plan_json"])
    except (TypeError, ValueError):
        return None
    if not isinstance(plan, dict) or plan.get("kind") != "goal_draft" or not isinstance(plan.get("items"), list):
        return None
    return plan


def goal_task_id(run_id: str, n: int) -> str:
    """The id item *n* of a goal draft gets once confirmed. Fixed in advance,
    so the worker instructions the owner reads are the ones the card carries."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "ceo-pack:goal:%s:%d" % (run_id, int(n))))


def _bridge():
    try:
        from . import kanban_bridge
    except ImportError:
        import kanban_bridge
    return kanban_bridge


def goal_confirm_code(run: Optional[dict], db_path: Optional[str] = None) -> Optional[str]:
    """Short code for exactly what the owner was shown: the goal, the items,
    and every card they become (full worker instructions, the profile it runs
    as, its order). Anything changed after the owner looked gets a new code."""
    if not goal_draft(run):
        return None
    return _goal_code(run, _bridge().goal_cards(run, db_path)["digests"])


def _goal_code(run: dict, digests: dict) -> Optional[str]:
    return confirm_code(hashlib.sha256(json.dumps(
        [run.get("goal") or "", run["plan_json"], digests], sort_keys=True).encode("utf-8")).hexdigest())


def confirm_goal(run_id: str, code: Optional[str], actor: str, owner_for=None,
                 db_path: Optional[str] = None) -> dict:
    """Owner-only: turn a draft into tasks. One transaction: the run must
    still be a draft and the code must match the breakdown as stored, then
    every task and dependency is written and Type 2 tasks are assigned to
    ``owner_for(seat)`` (default: this agent's profile). Type 1 tasks stay
    proposed until the owner approves them. Returns {ok, reason, ...}."""
    owner_for = owner_for or (lambda seat: current_profile())
    given = (code or "").strip().lower()
    with _connect(db_path, immediate=True) as conn:
        row = conn.execute("SELECT * FROM task_runs WHERE run_id = ?", (run_id,)).fetchone()
        if row is None:
            return {"ok": False, "reason": "not_found"}
        run = dict(row)
        if run.get("status") != GOAL_DRAFT:
            return {"ok": False, "reason": "not_draft", "run_status": run.get("status")}
        plan = goal_draft(run)
        if plan is None:
            return {"ok": False, "reason": "not_draft", "run_status": run.get("status")}
        digests = _bridge().goal_cards(run, db_path)["digests"]
        expected = _goal_code(run, digests)
        if not given or given != expected:
            return {"ok": False, "reason": "code_mismatch"}
        ids, assigned, waiting = {}, [], []
        for it in plan["items"]:
            n = int(it["n"])
            tid = _insert_task_conn(
                conn, run_id, it["seat"], it["title"], description=it.get("description") or "",
                task_key="goal:%d" % n, due_date=it.get("due_date"),
                approval_required=bool(it.get("approval_required")), risk_flags=it.get("risk_flags") or [],
                metadata={"goal_item": n}, task_id=goal_task_id(run_id, n))
            ids[n] = tid
            for d in it.get("depends_on") or []:
                conn.execute("INSERT INTO task_dependencies (task_id, depends_on_task_id) VALUES (?, ?)",
                             (tid, ids[int(d)]))
            if it.get("approval_required"):
                waiting.append(tid)
                continue
            owner = owner_for(it["seat"]) or current_profile()
            now = datetime.now(timezone.utc).isoformat()
            conn.execute("UPDATE tasks SET owner = ?, status = 'assigned', updated_at = ? WHERE id = ? AND status = 'proposed'",
                         (owner, now, tid))
            _log_history(conn, tid, "proposed", "assigned", actor, "Assigned to %s when the owner confirmed the goal" % owner)
            assigned.append(tid)
        # The owner has now read and confirmed these exact cards. That lets the
        # board take them; it approves no action and mints no ticket.
        _confirm_cards_conn(conn, run_id, digests, actor)
        conn.execute("UPDATE task_runs SET status = 'planned', updated_at = ? WHERE run_id = ? AND status = ?",
                     (datetime.now(timezone.utc).isoformat(), run_id, GOAL_DRAFT))
    return {"ok": True, "reason": None, "run_id": run_id, "task_ids": [ids[k] for k in sorted(ids)],
            "assigned": assigned, "awaiting_approval": waiting}


def discard_goal(run_id: str, db_path: Optional[str] = None) -> dict:
    """Owner-only: drop a draft. Only a draft can be discarded; nothing
    else about the registry changes."""
    with _connect(db_path, immediate=True) as conn:
        cur = conn.execute("UPDATE task_runs SET status = ?, updated_at = ? WHERE run_id = ? AND status = ?",
                           (GOAL_DISCARDED, datetime.now(timezone.utc).isoformat(), run_id, GOAL_DRAFT))
        if cur.rowcount == 1:
            return {"ok": True, "reason": None}
        row = conn.execute("SELECT status FROM task_runs WHERE run_id = ?", (run_id,)).fetchone()
    return {"ok": False, "reason": "not_found" if row is None else "not_draft"}


def get_goal_drafts(limit: int = 20, db_path: Optional[str] = None) -> list[dict]:
    """Draft runs waiting for the owner, newest first."""
    with _connect(db_path) as conn:
        rows = conn.execute("SELECT * FROM task_runs WHERE status = ? ORDER BY created_at DESC LIMIT ?",
                            (GOAL_DRAFT, max(0, int(limit)))).fetchall()
    return [dict(r) for r in rows]


# ---------- Tasks ----------

def create_task(
    run_id: Optional[str],
    seat: str,
    title: str,
    description: str = "",
    task_key: Optional[str] = None,
    due_date: Optional[str] = None,
    owner: Optional[str] = None,
    model_route: Optional[str] = None,
    approval_required: bool = False,
    risk_flags: Optional[list] = None,
    parent_task_id: Optional[str] = None,
    metadata: Optional[dict] = None,
    tool_name: Optional[str] = None,
    arguments: Optional[dict] = None,
    db_path: Optional[str] = None,
    new_run_goal: Optional[str] = None,
    depends_on: Optional[list] = None,
) -> str:
    """Create a new task. Returns task_id (UUID).

    ``depends_on``: ids of existing tasks that must finish first, written in
    the same transaction. An unknown id raises ValueError and creates nothing.

    Idempotent on task_key within a run: creating twice with the same
    (run_id, task_key) returns the existing task id instead of a
    duplicate row. The lookup and the insert happen in one IMMEDIATE
    transaction, backed by a unique index (review #28).

    ``run_id=None`` with ``new_run_goal`` opens a new run for the task in
    the same transaction, so a failed create never leaves an orphan run.

    Stage 1 gate: tool_name + arguments record the exact action this
    task will execute (tool name, SHA-256 of the canonical arguments and
    a redacted preview). Approving the task later mints a one-time
    ticket for that exact action. Invalid action params are ignored (the
    task is still created, with no action recorded).
    """
    if run_id is None and not new_run_goal:
        raise ValueError("run_id or new_run_goal is required")
    with _connect(db_path, immediate=True) as conn:
        if task_key is not None and run_id is not None:
            row = conn.execute(
                "SELECT id FROM tasks WHERE run_id = ? AND task_key = ?",
                (run_id, task_key)
            ).fetchone()
            if row:
                return row["id"]
        before = list(dict.fromkeys(depends_on or []))
        for dep in before:
            if not conn.execute("SELECT 1 FROM tasks WHERE id = ?", (dep,)).fetchone():
                raise ValueError("depends_on names a task that doesn't exist: %s" % str(dep)[:80])
        if run_id is None:
            run_id = _insert_run_conn(conn, new_run_goal, seat)
        task_id = _insert_task_conn(
            conn, run_id, seat, title, description=description, task_key=task_key,
            due_date=due_date, owner=owner, model_route=model_route,
            approval_required=approval_required, risk_flags=risk_flags,
            parent_task_id=parent_task_id, metadata=metadata,
            tool_name=tool_name, arguments=arguments)
        # A new task has nothing waiting for it, so this can't make a loop.
        conn.executemany("INSERT INTO task_dependencies (task_id, depends_on_task_id) VALUES (?, ?)",
                         [(task_id, dep) for dep in before])
        return task_id


def _insert_run_conn(conn: sqlite3.Connection, goal: str, head_seat: str,
                     model_key: str = "free_default", status: str = "planned") -> str:
    run_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        """INSERT INTO task_runs (run_id, goal, head_seat, model_key, status, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (run_id, _redact(goal), head_seat, model_key, status, now, now))
    return run_id


def _insert_task_conn(conn: sqlite3.Connection, run_id: str, seat: str, title: str,
                      description: str = "", task_key: Optional[str] = None,
                      due_date: Optional[str] = None, owner: Optional[str] = None,
                      model_route: Optional[str] = None, approval_required: bool = False,
                      risk_flags: Optional[list] = None, parent_task_id: Optional[str] = None,
                      metadata: Optional[dict] = None, tool_name: Optional[str] = None,
                      arguments: Optional[dict] = None, status: str = "proposed",
                      task_id: Optional[str] = None) -> str:
    title, description = _redact(title), _redact(description)
    task_id = task_id or str(uuid.uuid4())
    now = datetime.now(timezone.utc).isoformat()
    action_tool, action_hash = _action_pair(tool_name, arguments)
    conn.execute(
        """INSERT INTO tasks (
            id, run_id, task_key, seat, title, description, status, priority,
            owner, model_route, due_date, created_at, updated_at, started_at,
            approval_required, risk_flags, parent_task_id, metadata,
            action_tool, action_args_hash, action_preview
        ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            task_id, run_id, task_key, seat, title, description, status,
            owner, model_route, due_date, now, now, now if status == "running" else None,
            approval_required, json.dumps(risk_flags or []), parent_task_id,
            json.dumps(metadata or {}), action_tool, action_hash,
            action_preview(action_tool, arguments) if action_tool else None
        )
    )
    _log_history(conn, task_id, None, "proposed", "system", "Task created")
    return task_id


def _log_history(
    conn: sqlite3.Connection,
    task_id: str,
    from_status: Optional[str],
    to_status: str,
    actor: str,
    note: str = ""
) -> None:
    conn.execute(
        """INSERT INTO task_history (task_id, from_status, to_status, actor, note, at)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (task_id, from_status, to_status, actor, _redact(note), datetime.now(timezone.utc).isoformat())
    )


def get_task(task_id: str, db_path: Optional[str] = None) -> Optional[dict]:
    with _connect(db_path) as conn:
        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if not row:
        return None
    d = dict(row)
    # Parse JSON fields
    for field in ("risk_flags", "metadata"):
        if d.get(field):
            try:
                d[field] = json.loads(d[field])
            except json.JSONDecodeError:
                d[field] = {}
    if d.get("result_json"):
        try:
            d["result"] = json.loads(d["result_json"])
        except json.JSONDecodeError:
            d["result"] = {}
    if d.get("error_json"):
        try:
            d["error"] = json.loads(d["error_json"])
        except json.JSONDecodeError:
            d["error"] = {}
    return d


def get_tasks_by_run(run_id: str, db_path: Optional[str] = None) -> list[dict]:
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM tasks WHERE run_id = ? ORDER BY created_at", (run_id,)
        ).fetchall()
    tasks = []
    for row in rows:
        d = dict(row)
        for field in ("risk_flags", "metadata"):
            if d.get(field):
                try:
                    d[field] = json.loads(d[field])
                except json.JSONDecodeError:
                    d[field] = {}
        tasks.append(d)
    return tasks


def get_tasks_by_seat(seat: str, status: Optional[str] = None, db_path: Optional[str] = None) -> list[dict]:
    with _connect(db_path) as conn:
        if status:
            rows = conn.execute(
                "SELECT * FROM tasks WHERE seat = ? AND status = ? ORDER BY created_at DESC",
                (seat, status)
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM tasks WHERE seat = ? ORDER BY created_at DESC", (seat,)
            ).fetchall()
    tasks = []
    for row in rows:
        d = dict(row)
        for field in ("risk_flags", "metadata"):
            if d.get(field):
                try:
                    d[field] = json.loads(d[field])
                except json.JSONDecodeError:
                    d[field] = {}
        tasks.append(d)
    return tasks


# Legal lifecycle transitions (plugin.yaml). update_task_status enforces
# this table: stage skips, backwards moves, and any move out of a
# terminal state are refused (return False, no change, no history).
# proposed -> approved is the owner-approval step; approve_task() is the
# usual path, but the raw transition is legal too (concurrent-update
# tests drive proposed -> approved through here).
_LEGAL_TRANSITIONS = {
    ("proposed", "approved"),
    ("proposed", "rejected"),
    ("approved", "assigned"),
    ("assigned", "running"),
    ("running", "blocked"),
    ("running", "completed"),
    ("running", "failed"),
    ("blocked", "running"),
    ("blocked", "failed"),
    ("completed", "verified"),
    ("failed", "running"),
}

# Statuses in which a task's approval tickets stop authorizing anything.
_TICKET_ENDING_STATUSES = frozenset({"rejected", "failed", "completed", "verified"})
# Statuses in which a live ticket may authorize its exact action.
_TICKET_USABLE_STATUSES = ("approved", "assigned", "running")


def update_task_status(
    task_id: str,
    new_status: str,
    actor: str = "system",
    note: str = "",
    result: Optional[dict] = None,
    error: Optional[dict] = None,
    db_path: Optional[str] = None
) -> bool:
    """Transition task to a new status. Returns True if changed.

    Illegal transitions (not in _LEGAL_TRANSITIONS) return False and
    leave the row untouched; unknown statuses raise ValueError.
    """
    valid_statuses = {"proposed", "approved", "assigned", "running", "blocked", "completed", "verified", "failed", "rejected"}
    if new_status not in valid_statuses:
        raise ValueError(f"Invalid status: {new_status}. Valid: {valid_statuses}")

    now = datetime.now(timezone.utc).isoformat()
    with _connect(db_path, immediate=True) as conn:
        # Get current status for history (inside the write transaction)
        row = conn.execute("SELECT status FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if not row:
            return False
        old_status = row["status"]
        if old_status == new_status:
            return False
        if (old_status, new_status) not in _LEGAL_TRANSITIONS:
            return False

        # Build update
        updates = ["status = ?", "updated_at = ?"]
        params = [new_status, now]

        if new_status == "running":
            # The first start stays the start: a block or a retry doesn't
            # reset how long the work has taken. Running again isn't done.
            updates.append("started_at = COALESCE(started_at, ?)")
            params.append(now)
            updates.append("completed_at = NULL")
            if old_status == "failed":
                updates.append("retry_count = COALESCE(retry_count, 0) + 1")
        if new_status in ("completed", "verified", "failed", "rejected"):
            updates.append("completed_at = ?")
            params.append(now)
        if result is not None:
            updates.append("result_json = ?")
            params.append(json.dumps(result))
        if error is not None:
            updates.append("error_json = ?")
            params.append(json.dumps(error))

        # Compare-and-set: only move the row if it is still in the state we
        # read. Belt and braces with BEGIN IMMEDIATE above.
        params.extend([task_id, old_status])
        cur = conn.execute(
            f"UPDATE tasks SET {', '.join(updates)} WHERE id = ? AND status = ?", params)
        changed = cur.rowcount == 1
        if changed:
            _log_history(conn, task_id, old_status, new_status, actor, note)
            if new_status in _TICKET_ENDING_STATUSES:
                # A task that is rejected, failed, completed or verified
                # must never be executable on a stale approval: revoke its
                # live tickets in the same transaction. A retry after
                # failure needs a fresh owner approval.
                _revoke_tokens_for_task_conn(conn, task_id, actor)
    return changed


def assign_task(task_id: str, owner: str, model_route: Optional[str] = None, db_path: Optional[str] = None) -> bool:
    """Assign task to an owner/profile and optionally a model route."""
    with _connect(db_path) as conn:
        conn.execute(
            "UPDATE tasks SET owner = ?, model_route = ?, updated_at = ? WHERE id = ?",
            (owner, model_route, datetime.now(timezone.utc).isoformat(), task_id)
        )
        changed = conn.total_changes > 0
        if changed:
            _log_history(conn, task_id, None, "assigned", "system", f"Assigned to {owner}")
    return changed


def move_to_assigned(task_id: str, actor: str = "system", note: str = "", db_path: Optional[str] = None) -> bool:
    """Assign-operation transition: proposed/approved -> assigned.

    ceo_task_assign binds an owner AND activates the task in one step, so
    it legitimately moves a merely-proposed task to assigned. The raw
    update_task_status() table still refuses proposed -> assigned (a stage
    skip); this is the assign operation's own path, not the raw one.
    Returns True if the task moved to assigned.
    """
    now = datetime.now(timezone.utc).isoformat()
    with _connect(db_path, immediate=True) as conn:
        row = conn.execute("SELECT status, approval_required FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if not row or row["status"] not in ("proposed", "approved"):
            return False
        old_status = row["status"]
        if old_status == "proposed" and row["approval_required"]:
            return False   # Type 1: only the owner's approval opens this gate
        cur = conn.execute(
            "UPDATE tasks SET status = 'assigned', updated_at = ? WHERE id = ? AND status = ?",
            (now, task_id, old_status)
        )
        changed = cur.rowcount == 1
        if changed:
            _log_history(conn, task_id, old_status, "assigned", actor, note)
        return changed


def approve_task(task_id: str, approved_by: str, note: Optional[str] = None, tool_name: Optional[str] = None, arguments: Optional[dict] = None, minted_via: str = "chat", db_path: Optional[str] = None, passkey: Optional[dict] = None) -> bool:
    """Mark task as approved (for Type 1 gates). Returns True when the
    status moved to approved.

    Stage 1 gate: approving also mints a one-time approval ticket when
    the task names the exact action — either the task row's recorded
    action_tool / action_args_hash, or the tool_name + arguments passed
    here (hashed immediately; raw values are never stored). A task with
    no recorded action still flips to approved, but NO ticket is minted:
    approving alone authorizes nothing. Minting is idempotent per
    (task, tool, args), in the same transaction as the approval.

    ``passkey``: a checked owner passkey approval (take_passkey_approval)
    for the task's recorded action; the minted ticket carries it. If it
    doesn't match the recorded action, nothing is approved."""
    now = datetime.now(timezone.utc).isoformat()
    with _connect(db_path, immediate=True) as conn:
        row = conn.execute(
            "SELECT action_tool, action_args_hash FROM tasks WHERE id = ? AND status = 'proposed'",
            (task_id,),
        ).fetchone()
        if not row:
            return False
        action_tool, action_hash = _action_pair(tool_name, arguments)
        preview = action_preview(action_tool, arguments) if action_tool else None
        if row["action_tool"] and row["action_args_hash"]:
            # A recorded action is fixed: approval covers exactly what the
            # owner was shown, never a different action passed at approval.
            action_tool = row["action_tool"]
            action_hash = row["action_args_hash"]
            preview = None
        if passkey is not None:
            pl = passkey.get("payload") or {}
            if not (action_tool and pl.get("task_id") == task_id and pl.get("tool_name") == action_tool
                    and pl.get("args_hash") == action_hash):
                return False
        elif action_tool and action_hash and _gate_settings_conn(conn)["mode"] == "block":
            return False   # block mode: only the owner's passkey approves an action
        cur = conn.execute(
            "UPDATE tasks SET status = 'approved', approved_at = ?, approved_by = ?, updated_at = ?, action_tool = COALESCE(?, action_tool), action_args_hash = COALESCE(?, action_args_hash), action_preview = COALESCE(?, action_preview) WHERE id = ? AND status = 'proposed'",
            (now, approved_by, now, action_tool, action_hash, preview, task_id)
        )
        changed = cur.rowcount == 1
        if changed:
            _log_history(conn, task_id, "proposed", "approved", approved_by, note or "Type 1 approval granted")
            if action_tool and action_hash:
                _mint_token_conn(conn, task_id, action_tool, action_hash, approved_by, minted_via,
                                 passkey=passkey)
    return changed


# What ask_again answers when it changes nothing.
ASK_AGAIN_NO = ("not_found", "not_type1", "not_failed", "hermes_retries", "moved")


def ask_again(task_id: str, actor: str = "system", note: str = "", db_path: Optional[str] = None) -> str:
    """failed -> proposed for a Type 1 task: it waits for the owner's approval
    again (v0.8.0). Returns "asked", or one of ASK_AGAIN_NO and changes nothing.

    The old approval is spent: it is cleared, any live ticket is revoked, and
    only a new owner approval lets the task go on. The recorded action stays
    exactly as it was. Asking gives nothing away, so an agent may do it.
    The card of the failed try is let go of (see kanban_bridge), so an approved
    task can go back on Hermes Kanban."""
    now = datetime.now(timezone.utc).isoformat()
    with _connect(db_path, immediate=True) as conn:
        row = conn.execute("SELECT status, approval_required FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if not row:
            return "not_found"
        if not row["approval_required"]:
            return "not_type1"
        if row["status"] != "failed":
            return "not_failed"
        if conn.execute("SELECT 1 FROM kanban_links WHERE ceo_task_id = ? AND status IN ('created', 'running')",
                        (task_id,)).fetchone():
            return "hermes_retries"   # Hermes is about to try it again by itself
        cur = conn.execute(
            "UPDATE tasks SET status = 'proposed', approved_at = NULL, approved_by = NULL, completed_at = NULL, "
            "retry_count = COALESCE(retry_count, 0) + 1, updated_at = ? WHERE id = ? AND status = 'failed'",
            (now, task_id))
        if cur.rowcount != 1:
            return "moved"
        _revoke_tokens_for_task_conn(conn, task_id, actor)
        conn.execute("UPDATE kanban_links SET status = 'archived', updated_at = ? WHERE ceo_task_id = ? "
                     "AND status = 'blocked'", (now, task_id))
        _log_history(conn, task_id, "failed", "proposed", actor, note or "Asked the owner again after it failed")
    return "asked"


def complete_task(task_id: str, actor: str = "system", note: str = "", db_path: Optional[str] = None) -> bool:
    """Mark a running task completed. Completed is NOT verified: the
    legal-transition table allows completed only from running, and nothing
    here touches the verified state — verification is a separate step
    (completed -> verified) and has no tool yet. Returns True when the
    task moved to completed."""
    return update_task_status(task_id, "completed", actor=actor, note=note, db_path=db_path)


def start_task(task_id: str, actor: str = "system", note: str = "", db_path: Optional[str] = None) -> tuple:
    """assigned / blocked / failed -> running, for work done outside the
    board. Returns (outcome, waits_for): "started", "already_running",
    "not_found", "refused", "awaiting_approval" (a Type 1 task with no
    recorded owner approval never starts, whatever its status says),
    "ask_again" (a failed Type 1 task for one exact action: see ask_again), or
    "waiting" with the unfinished prerequisites. Starting opens no gate and
    mints no ticket."""
    task = get_task(task_id, db_path=db_path)
    if not task:
        return "not_found", []
    if task["status"] == "running":
        return "already_running", []
    if task.get("approval_required") and not task.get("approved_at"):
        return "awaiting_approval", []
    if task["status"] == "failed" and task.get("approval_required") and task.get("action_tool"):
        return "ask_again", []   # its one-time ticket ended with the failed try
    if task["status"] not in ("assigned", "blocked", "failed"):
        return "refused", []
    waits = open_prerequisites(task_id, db_path=db_path)
    if waits:
        return "waiting", waits
    ok = update_task_status(task_id, "running", actor=actor, note=note, db_path=db_path)
    return ("started" if ok else "refused"), []


def try_assign_task(task_id: str, owner: str, model_route: Optional[str] = None, actor: str = "system", db_path: Optional[str] = None) -> tuple:
    """Assign with duplicate protection. Returns (outcome, task_or_None).

    Outcomes:
    - "assigned": fresh assign (proposed/approved -> assigned, owner set).
    - "already_assigned": the task is already assigned to this owner —
      idempotent success, nothing changed, no duplicate work, no history
      row (a no-op is not an event).
    - "conflict": the task is already assigned to a DIFFERENT owner —
      refused, owner unchanged, no silent overwrite.
    - "refused": status cannot be assigned (running/blocked/failed or any
      terminal state) — the legal-transition table is the authority.
    - "awaiting_approval": a Type 1 task (approval_required) that the
      owner has not approved yet — refused, nothing written. The owner
      approves in the dashboard or with /task-approve; the model cannot.
    - "not_found": no such task.
    One transaction: the read, the decision, and the write happen together,
    so a concurrent assign cannot slip between the check and the write.
    Assign stays staging only, never a security boundary (Type 1 gate
    design): this stops duplicate work, it authorizes nothing.
    """
    now = datetime.now(timezone.utc).isoformat()
    # BEGIN IMMEDIATE: the read below happens inside the write transaction,
    # so two concurrent assigns cannot both see "proposed" and both write.
    with _connect(db_path, immediate=True) as conn:
        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if not row:
            return "not_found", None
        status = row["status"]
        current_owner = row["owner"]
        if status == "assigned":
            if current_owner == owner:
                return "already_assigned", dict(row)
            return "conflict", dict(row)
        if status not in ("proposed", "approved"):
            return "refused", dict(row)
        if row["approval_required"] and status != "approved":
            return "awaiting_approval", dict(row)
        cur = conn.execute(
            "UPDATE tasks SET owner = ?, model_route = ?, status = 'assigned', updated_at = ? WHERE id = ? AND status = ?",
            (owner, model_route, now, task_id, status)
        )
        if cur.rowcount != 1:
            return "refused", dict(row)
        _log_history(conn, task_id, status, "assigned", actor, "Assigned to %s" % owner)
        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return "assigned", dict(row)


def _reaches(conn: sqlite3.Connection, start: str, target: str) -> bool:
    """Does *start* wait, directly or through others, for *target*?"""
    return conn.execute(
        """WITH RECURSIVE up(id) AS (
               SELECT depends_on_task_id FROM task_dependencies WHERE task_id = ?
               UNION
               SELECT d.depends_on_task_id FROM task_dependencies d JOIN up ON d.task_id = up.id)
           SELECT 1 FROM up WHERE id = ? LIMIT 1""", (start, target)).fetchone() is not None


def add_task_dependency(task_id: str, depends_on_task_id: str, db_path: Optional[str] = None) -> bool:
    """Add a dependency: task_id depends on depends_on_task_id. False when it
    exists already, names an unknown task, or would make tasks wait for each
    other in a loop (none of them could ever start)."""
    with _connect(db_path, immediate=True) as conn:
        if task_id == depends_on_task_id or _reaches(conn, depends_on_task_id, task_id):
            return False
        try:
            conn.execute(
                "INSERT INTO task_dependencies (task_id, depends_on_task_id) VALUES (?, ?)",
                (task_id, depends_on_task_id)
            )
            return True
        except sqlite3.IntegrityError:
            return False  # already exists or invalid FK


def get_task_dependencies(task_id: str, db_path: Optional[str] = None) -> list[str]:
    """Get task IDs this task depends on."""
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT depends_on_task_id FROM task_dependencies WHERE task_id = ?", (task_id,)
        ).fetchall()
    return [r["depends_on_task_id"] for r in rows]


def get_dependent_tasks(task_id: str, db_path: Optional[str] = None) -> list[str]:
    """Get task IDs that depend on this task."""
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT task_id FROM task_dependencies WHERE depends_on_task_id = ?", (task_id,)
        ).fetchall()
    return [r["task_id"] for r in rows]


def open_prerequisites(task_id: str, db_path: Optional[str] = None) -> list[dict]:
    """The tasks this one waits for that aren't completed or verified yet."""
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT t.id, t.title, t.seat, t.status, t.due_date FROM task_dependencies d "
            "JOIN tasks t ON t.id = d.depends_on_task_id "
            "WHERE d.task_id = ? AND t.status NOT IN ('completed', 'verified') ORDER BY t.created_at",
            (task_id,)).fetchall()
    return [dict(r) for r in rows]


def are_dependencies_met(task_id: str, db_path: Optional[str] = None) -> bool:
    """Check if all dependencies are completed/verified."""
    return not open_prerequisites(task_id, db_path)


def increment_retry(task_id: str, db_path: Optional[str] = None) -> int:
    """Increment retry count, return new count."""
    with _connect(db_path) as conn:
        conn.execute(
            "UPDATE tasks SET retry_count = retry_count + 1, updated_at = ? WHERE id = ?",
            (datetime.now(timezone.utc).isoformat(), task_id)
        )
        row = conn.execute("SELECT retry_count FROM tasks WHERE id = ?", (task_id,)).fetchone()
    return row["retry_count"] if row else 0


def get_task_history(task_id: str, db_path: Optional[str] = None) -> list[dict]:
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM task_history WHERE task_id = ? ORDER BY at", (task_id,)
        ).fetchall()
    return [dict(r) for r in rows]


# ---------- Delegated execution records (v0.5.0 Phase 3) ----------
# The Hermes host reports per-task execution metadata on a delegate_task
# result entry (tools/delegate_tool_child_run.py): route, tokens, cost_usd,
# cost_status, api_calls, duration_seconds, exit_reason, failure_reason.
# This is the ONLY shape recorded here. Cost is never estimated: when the
# host cannot compute it, cost_status is "unknown" and no cost is shown.

def _clean_execution(entry: Any) -> Optional[dict]:
    """Validate a host result entry into the storable execution record.

    Allowlisted fields only; everything else is dropped (summary/error
    prose, _child_* internals, tool_trace, anything key-shaped). Returns
    None when the entry is not a mapping.
    """
    if not isinstance(entry, dict):
        return None
    out: dict = {}
    route = entry.get("route")
    if isinstance(route, dict):
        clean_route = {}
        for key in ("backend", "label", "provider", "model",
                    "reasoning_effort", "service_tier"):
            value = route.get(key)
            if isinstance(value, str) and value.strip():
                clean_route[key] = value.strip()
        for key in ("fallback_activated", "refused"):
            if route.get(key) is True:
                clean_route[key] = True
        if clean_route:
            out["route"] = clean_route
    tokens = entry.get("tokens")
    if isinstance(tokens, dict):
        clean_tokens = {}
        for key in ("input", "output"):
            value = tokens.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                clean_tokens[key] = value
        if clean_tokens:
            out["tokens"] = clean_tokens
    cost = entry.get("cost_usd")
    if isinstance(cost, (int, float)) and not isinstance(cost, bool) and cost >= 0:
        out["cost_usd"] = round(float(cost), 6)
    cost_status = entry.get("cost_status")
    out["cost_status"] = (cost_status.strip() if isinstance(cost_status, str)
                          and cost_status.strip() else "unknown")
    api_calls = entry.get("api_calls")
    if isinstance(api_calls, int) and not isinstance(api_calls, bool) and api_calls >= 0:
        out["api_calls"] = api_calls
    duration = entry.get("duration_seconds")
    if isinstance(duration, (int, float)) and not isinstance(duration, bool) and duration >= 0:
        out["duration_seconds"] = round(float(duration), 3)
    for key in ("exit_reason", "failure_reason", "status"):
        value = entry.get(key)
        if isinstance(value, str) and value.strip():
            out[key] = value.strip()
    if entry.get("truncated") is True:
        out["truncated"] = True
    task_index = entry.get("task_index")
    if isinstance(task_index, int) and not isinstance(task_index, bool) and task_index >= 0:
        out["task_index"] = task_index
    return out


def execution_from_metadata(metadata: Any) -> dict:
    """Validated execution record out of a task's parsed metadata.

    Returns {} when absent. Re-validates on read: a hand-edited DB cannot
    smuggle fields past the API. ``recorded_at`` is preserved when present.
    """
    if not isinstance(metadata, dict):
        return {}
    raw = metadata.get("execution")
    if not isinstance(raw, dict):
        return {}
    clean = _clean_execution(raw)
    if clean is None:
        return {}
    recorded_at = raw.get("recorded_at")
    if isinstance(recorded_at, str) and recorded_at.strip():
        clean["recorded_at"] = recorded_at.strip()
    return clean


def record_execution(task_id: str, entry: Any, db_path: Optional[str] = None) -> bool:
    """Record a host delegate_task result entry on a task.

    Stores the validated record under ``metadata["execution"]`` (no schema
    change; existing DBs unaffected). Returns True when stored, False for a
    missing task or an unusable entry. Never raises.
    """
    try:
        clean = _clean_execution(entry)
        if clean is None:
            return False
        with _connect(db_path) as conn:
            row = conn.execute(
                "SELECT metadata FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if not row:
                return False
            try:
                metadata = json.loads(row["metadata"]) if row["metadata"] else {}
            except json.JSONDecodeError:
                metadata = {}
            if not isinstance(metadata, dict):
                metadata = {}
            clean["recorded_at"] = datetime.now(timezone.utc).isoformat()
            metadata["execution"] = clean
            conn.execute(
                "UPDATE tasks SET metadata = ?, updated_at = ? WHERE id = ?",
                (json.dumps(metadata), datetime.now(timezone.utc).isoformat(), task_id))
        return True
    except Exception:
        return False


def get_execution(task_id: str, db_path: Optional[str] = None) -> dict:
    """Validated execution record for a task, {} when none recorded."""
    task = get_task(task_id, db_path=db_path)
    if not task:
        return {}
    return execution_from_metadata(task.get("metadata"))


# ---------- Query helpers ----------

def roster_snapshot_path(db_path: Optional[str] = None) -> Path:
    """Where the roster snapshot lives: next to the task DB.

    The agent process writes it when install config is applied; the
    dashboard process reads it back. Same resolution as the DB itself,
    so the CEO_PACK_TASK_DB override moves both together.
    """
    return _resolve_db_path(db_path).parent / "ceo_pack_roster.json"


def _parse_task_row(row: sqlite3.Row) -> dict:
    d = dict(row)
    for field in ("risk_flags", "metadata"):
        if d.get(field):
            try:
                d[field] = json.loads(d[field])
            except json.JSONDecodeError:
                d[field] = {}
    return d


def _task_filter(status, seat, run_id, seats) -> tuple:
    where, params = ["1 = 1"], []
    for column, value in (("status", status), ("seat", seat), ("run_id", run_id)):
        if value:
            where.append(column + " = ?")
            params.append(value)
    seat_sql, seat_params = _seat_clause(seats, column="seat")
    return " WHERE " + " AND ".join(where) + seat_sql, params + list(seat_params)


def list_tasks(limit: int = 100, status: Optional[str] = None,
               seat: Optional[str] = None, run_id: Optional[str] = None,
               db_path: Optional[str] = None, seats: Optional[frozenset] = None) -> list[dict]:
    """Tasks matching every filter given, newest first. ``seats`` limits it
    to what a seat's agent may see (None = everything). Read-only."""
    where, params = _task_filter(status, seat, run_id, seats)
    with _connect(db_path) as conn:
        rows = conn.execute("SELECT * FROM tasks" + where + " ORDER BY created_at DESC LIMIT ?",
                            (*params, max(0, int(limit)))).fetchall()
    return [_parse_task_row(r) for r in rows]


def count_tasks(status: Optional[str] = None, seat: Optional[str] = None, run_id: Optional[str] = None,
                db_path: Optional[str] = None, seats: Optional[frozenset] = None) -> int:
    where, params = _task_filter(status, seat, run_id, seats)
    with _connect(db_path) as conn:
        return conn.execute("SELECT COUNT(*) FROM tasks" + where, params).fetchone()[0]


def get_task_runs(limit: int = 20, db_path: Optional[str] = None) -> list[dict]:
    """Orchestration runs, newest first. Read-only."""
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM task_runs ORDER BY created_at DESC LIMIT ?",
            (max(0, int(limit)),)
        ).fetchall()
    return [dict(r) for r in rows]


def get_run_count(db_path: Optional[str] = None) -> int:
    """Total orchestration runs. Read-only."""
    with _connect(db_path) as conn:
        row = conn.execute("SELECT COUNT(*) AS n FROM task_runs").fetchone()
    return row["n"] if row else 0


def get_status_counts(db_path: Optional[str] = None) -> dict:
    """Task counts by lifecycle status. A count is a read, never an inference."""
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT status, COUNT(*) AS n FROM tasks GROUP BY status"
        ).fetchall()
    return {r["status"]: r["n"] for r in rows}


def get_recent_history(limit: int = 50, db_path: Optional[str] = None) -> list[dict]:
    """Most recent task-history events across all tasks, newest first.

    Each event carries the task title + seat so the activity feed can show
    it without a second lookup. Read-only.
    """
    with _connect(db_path) as conn:
        rows = conn.execute(
            """SELECT h.id, h.task_id, h.from_status, h.to_status, h.actor,
                      h.note, h.at, t.title, t.seat
               FROM task_history h
               JOIN tasks t ON t.id = h.task_id
               ORDER BY h.at DESC, h.id DESC LIMIT ?""",
            (max(0, int(limit)),)
        ).fetchall()
    return [dict(r) for r in rows]


def get_seat_last_activity(db_path: Optional[str] = None) -> dict:
    """Latest registry activity per seat, as ISO timestamps.

    A seat's last activity is the newest of (a) the ``updated_at`` of any
    task owned by the seat and (b) any task-history event on one of the
    seat's tasks. Seats with no tasks and no history are absent from the
    result — the caller shows "unknown", never an invented timestamp.
    Read-only. Used by the dashboard org chart so the seat that is
    working can light up; assigned is still not "executing".
    """
    with _connect(db_path) as conn:
        out = {r["seat"]: r["at"] for r in conn.execute(
            "SELECT seat, MAX(updated_at) AS at FROM tasks GROUP BY seat").fetchall()}
        # Newest events first, by index: each seat's first hit is its newest,
        # so the scan stops as soon as every seat has one.
        left = set(out)
        for r in conn.execute(
                "SELECT t.seat AS seat, h.at AS at FROM task_history h JOIN tasks t ON t.id = h.task_id "
                "ORDER BY h.at DESC"):
            if r["seat"] in left:
                left.discard(r["seat"])
                out[r["seat"]] = max(out[r["seat"]], r["at"])
                if not left:
                    break
    return out


CHAT_TITLE_MAX = 80
_CHAT_PHASES = ("submit", "done")


def _chat_title(text: str) -> str:
    line = " ".join(str(text or "").split())
    if not line:
        return "Chat"
    return line if len(line) <= CHAT_TITLE_MAX else line[:CHAT_TITLE_MAX - 1].rstrip() + "…"


class ChatSeatMismatch(ValueError):
    """A chat turn named a different seat than the one its session opened with."""


def record_chat_turn(
    seat: str,
    session_id: str,
    text: str = "",
    phase: str = "submit",
    actor: str = "owner (chat)",
    db_path: Optional[str] = None,
) -> Optional[dict]:
    """Record one chat turn with a seat in the registry. Returns the task.

    One chat session is one task, keyed ``chat:<session_id>``. The first
    message the owner sends opens it: a run is created for it, the task
    is assigned to the seat and moves to running. Every later turn is a
    history event on that task, which is what lights the seat's Live dot
    (``get_seat_last_activity`` reads task history). ``phase`` is
    ``submit`` when the owner sends a message and ``done`` when the
    agent's reply finishes.

    A finished task (completed, verified, rejected) is not reopened by
    chat; the turn is still logged so the seat shows activity. A blocked
    or failed task moves back to running when the owner writes again.
    The owner closes a chat task with Mark complete, as with any task.
    """
    if phase not in _CHAT_PHASES:
        raise ValueError(f"Invalid chat phase: {phase}. Valid: {_CHAT_PHASES}")
    if not seat or not session_id:
        raise ValueError("seat and session_id are required")
    key = "chat:" + str(session_id)
    # One IMMEDIATE transaction for the lookup and the whole opening
    # (run + task + assigned + running), backed by a unique index on chat
    # keys: two first messages at once open one task, and a failure part
    # way leaves nothing behind (review #28).
    with _connect(db_path, immediate=True) as conn:
        row = conn.execute(
            "SELECT id, status, seat FROM tasks WHERE task_key = ? ORDER BY created_at LIMIT 1",
            (key,),
        ).fetchone()
        if row is not None and row["seat"] != seat:
            # Review #32: one chat session is one seat's task. A turn for
            # another seat never attaches to it.
            raise ChatSeatMismatch("chat session %s belongs to %s" % (session_id, row["seat"]))
        if row is None:
            if phase != "submit":
                return None   # a reply with no opening message has nothing to attach to
            title = _chat_title(text)
            run_id = _insert_run_conn(conn, title, seat, status="running")
            task_id = _insert_task_conn(
                conn, run_id, seat, title,
                description=str(text or ""),
                task_key=key,
                owner=seat,
                metadata={"source": "chat", "chat_session_id": str(session_id)},
                status="running",
            )
            _log_history(conn, task_id, "proposed", "assigned", actor, "Assigned to %s from chat" % seat)
            _log_history(conn, task_id, "assigned", "running", actor, "Owner started a chat")
    if row is None:
        return get_task(task_id, db_path=db_path)

    task_id, status = row["id"], row["status"]
    if phase == "submit" and status in ("assigned", "blocked", "failed"):
        update_task_status(task_id, "running", actor=actor, note="Owner sent a message", db_path=db_path)
    else:
        note = "Owner sent a message" if phase == "submit" else "Agent replied"
        now = datetime.now(timezone.utc).isoformat()
        with _connect(db_path) as conn:
            conn.execute("UPDATE tasks SET updated_at = ? WHERE id = ?", (now, task_id))
            _log_history(conn, task_id, status, status,
                         actor if phase == "submit" else "agent (%s)" % seat, note)
    return get_task(task_id, db_path=db_path)


def get_approval_history(limit: int = 50, db_path: Optional[str] = None) -> list[dict]:
    """History events where a task moved to approved or rejected — the
    owner's decision record.

    The approval center reads this; it is registry evidence, not a
    separate log the dashboard could drift from.
    """
    with _connect(db_path) as conn:
        rows = conn.execute(
            """SELECT h.id, h.task_id, h.from_status, h.to_status, h.actor,
                      h.note, h.at, t.title, t.seat
               FROM task_history h
               JOIN tasks t ON t.id = h.task_id
               WHERE h.to_status IN ('approved', 'rejected')
               ORDER BY h.at DESC, h.id DESC LIMIT ?""",
            (max(0, int(limit)),)
        ).fetchall()
    return [dict(r) for r in rows]


def get_pending_approvals(db_path: Optional[str] = None) -> list[dict]:
    """Tasks awaiting owner approval (Type 1)."""
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM tasks WHERE approval_required = 1 AND status = 'proposed' ORDER BY created_at"
        ).fetchall()
    return [dict(r) for r in rows]


def get_running_tasks(db_path: Optional[str] = None) -> list[dict]:
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM tasks WHERE status = 'running' ORDER BY started_at"
        ).fetchall()
    return [dict(r) for r in rows]


# Stuck = nothing will move it without someone stepping in: retries used up,
# or failed with no retry coming. CEO Pack never retries a task by itself, so
# a failed task waits for someone unless Hermes Kanban has its card back in
# line. (Before v0.8.0 a failed task counted only once its retries were used
# up, nothing counted retries, and so failed work never showed anywhere.)
_STUCK_SQL = """(t.status IN ('blocked', 'failed') AND (t.retry_count >= t.max_retries OR t.max_retries = 0)
                OR t.status = 'failed') AND NOT (t.status = 'failed' AND EXISTS (
                    SELECT 1 FROM kanban_links k WHERE k.ceo_task_id = t.id AND k.status IN ('created', 'running')))"""


def get_stuck_tasks(db_path: Optional[str] = None) -> list[dict]:
    """Tasks that won't move on their own (see _STUCK_SQL), oldest first."""
    with _connect(db_path) as conn:
        rows = conn.execute("SELECT * FROM tasks t WHERE %s ORDER BY t.updated_at" % _STUCK_SQL).fetchall()
    return [dict(r) for r in rows]


# ---------- Daily CEO brief (v0.7 phase 2) ----------
# A read of the registry, nothing else: what shipped, what is moving, what
# is stuck or late, and what waits on the owner. No model call, no writes,
# so it is safe to run on a schedule. "Today" is this machine's local date,
# the same day the dashboard's overdue flag uses.

_BRIEF_OPEN = ("proposed", "approved", "assigned", "running", "blocked")
_BRIEF_LIST_MAX = 25
# Open work nobody has touched for this long is worth a look.
QUIET_RUNNING_DAYS = 1
QUIET_WAITING_DAYS = 3


def _quiet_sql() -> str:
    """Open tasks sitting still for no stated reason. Left out: Type 1 tasks
    waiting for the owner and blocked ones (listed on their own), tasks that
    wait for unfinished work, and chats, which stay open on purpose."""
    return """((t.status = 'running' AND t.updated_at < ?) OR
               (t.status IN ('approved', 'assigned') AND t.updated_at < ?) OR
               (t.status = 'proposed' AND NOT t.approval_required AND t.updated_at < ?))
              AND COALESCE(t.task_key, '') NOT LIKE 'chat:%'
              AND NOT EXISTS (SELECT 1 FROM task_dependencies d JOIN tasks p ON p.id = d.depends_on_task_id
                              WHERE d.task_id = t.id AND p.status NOT IN ('completed', 'verified'))"""


def quiet_tasks(seats: Optional[frozenset] = None, now: Optional[datetime] = None,
                db_path: Optional[str] = None) -> list[dict]:
    """Open tasks with no sign of life, longest first, each with ``idle_days``."""
    now = now or datetime.now(timezone.utc)
    seat_sql, seat_params = _seat_clause(seats)
    running = (now - timedelta(days=QUIET_RUNNING_DAYS)).isoformat()
    waiting = (now - timedelta(days=QUIET_WAITING_DAYS)).isoformat()
    with _connect(db_path) as conn:
        rows = conn.execute("SELECT * FROM tasks t WHERE " + _quiet_sql() + seat_sql + " ORDER BY t.updated_at",
                            (running, waiting, waiting) + seat_params).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["idle_days"] = max(0, (now - _utc(d["updated_at"])).days)
        out.append(d)
    return out


def _utc(iso: str) -> datetime:
    dt = datetime.fromisoformat(str(iso))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _decisions():
    try:
        from . import decision_log
    except ImportError:
        import decision_log
    return decision_log


def _seat_words(seat: Optional[str]) -> str:
    """'myFinance (CFO)', or the owner's alias, as the roster shows it."""
    try:
        try:
            from . import orchestration as o
        except ImportError:
            import orchestration as o
        return o.display_seat(seat) or str(seat)
    except Exception:
        return str(seat)


def _brief_task(t: dict) -> dict:
    return {"task_id": t.get("id"), "title": t.get("title"), "seat": t.get("seat"),
            "seat_label": _seat_words(t.get("seat")),
            "status": t.get("status"), "due_date": t.get("due_date"),
            "run_id": t.get("run_id"), "approval_required": bool(t.get("approval_required"))}


def _local_day(iso: Optional[str]) -> Optional[str]:
    if not iso:
        return None
    try:
        dt = datetime.fromisoformat(str(iso))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone().date().isoformat()


def daily_brief(day: Optional[str] = None, seats: Optional[frozenset] = None,
                db_path: Optional[str] = None) -> dict:
    """The owner's brief for *day* (ISO date, default today), built only
    from the registry and limited to *seats* (``None``, i.e. ``ALL_SEATS``, = everything).

    Raises ValueError for a malformed *day*.
    """
    from datetime import date as _date, timedelta as _td
    today = _date.fromisoformat(day) if day else _date.today()
    day_s = today.isoformat()
    seat_sql, seat_params = _seat_clause(seats)
    # History is stored in UTC; widen the window a day each side and pick
    # the owner's local day in Python.
    lo = (today - _td(days=1)).isoformat()
    hi = (today + _td(days=2)).isoformat()
    with _connect(db_path) as conn:
        open_rows = [dict(r) for r in conn.execute(
            "SELECT * FROM tasks t WHERE t.status IN (%s)%s ORDER BY t.due_date IS NULL, t.due_date, t.created_at"
            % (",".join("?" * len(_BRIEF_OPEN)), seat_sql),
            _BRIEF_OPEN + seat_params).fetchall()]
        to_verify = [dict(r) for r in conn.execute(
            "SELECT * FROM tasks t WHERE t.status = 'completed'%s ORDER BY t.completed_at" % seat_sql,
            seat_params).fetchall()]
        events = [dict(r) for r in conn.execute(
            """SELECT h.task_id, h.to_status, h.actor, h.at, t.title, t.seat, t.status, t.due_date,
                      t.run_id, t.approval_required, t.id
               FROM task_history h JOIN tasks t ON t.id = h.task_id
               WHERE h.at >= ? AND h.at < ? AND h.to_status IN ('completed', 'verified', 'approved', 'rejected')%s
               ORDER BY h.at, h.id""" % seat_sql,
            (lo, hi) + seat_params).fetchall()]
        stuck = [dict(r) for r in conn.execute(
            "SELECT * FROM tasks t WHERE (%s)%s ORDER BY t.updated_at" % (_STUCK_SQL, seat_sql),
            seat_params).fetchall()]

    def _due(t):
        try:
            return _date.fromisoformat(str(t.get("due_date"))) if t.get("due_date") else None
        except ValueError:
            return None

    overdue = [t for t in open_rows if _due(t) and _due(t) < today]
    due_today = [t for t in open_rows if _due(t) == today]
    running = [t for t in open_rows if t["status"] == "running"]
    stuck_ids = {t["id"] for t in stuck}
    blocked = [t for t in open_rows if t["status"] == "blocked" and t["id"] not in stuck_ids]
    approvals = [t for t in open_rows if t["status"] == "proposed" and t.get("approval_required")]
    # Goal drafts wait on the owner too. A draft belongs to no seat yet, so a
    # seat-scoped caller doesn't see them (only the head seat drafts).
    drafts = []
    if seats is ALL_SEATS:
        for run in get_goal_drafts(limit=_BRIEF_LIST_MAX, db_path=db_path):
            plan = goal_draft(run) or {}
            drafts.append({"run_id": run.get("run_id"), "goal": run.get("goal"),
                           "head_seat": run.get("head_seat"), "items": len(plan.get("items") or [])})
    # What sits still, and what was decided, as things stand now.
    is_today = today == _date.today()
    quiet = quiet_tasks(seats, db_path=db_path) if is_today else []
    dl = _decisions()
    asked = dl.find(state=dl.AWAITING, seats=seats, limit=200, db_path=db_path)
    recheck = dl.find(review_by=day_s, seats=seats, limit=200, db_path=db_path)
    todays = [e for e in events if _local_day(e.get("at")) == day_s]
    shipped, seen = [], set()
    for e in todays:
        if e["to_status"] in ("completed", "verified") and e["task_id"] not in seen:
            seen.add(e["task_id"])
            shipped.append(e)
    decided = [{"task_id": e["task_id"], "title": e["title"], "seat": e["seat"],
                "decision": e["to_status"], "at": e["at"]}
               for e in todays if e["to_status"] in ("approved", "rejected")
               and e.get("approval_required") and str(e.get("actor") or "").startswith("owner")]

    # Top 3: what needs the owner or is going wrong, most urgent first.
    top: list = []
    def _add(kind, t, words):
        if len(top) < 3 and all(x["task_id"] != t.get("id") for x in top):
            who = _seat_words(t.get("seat"))
            top.append({"kind": kind, "task_id": t.get("id"), "seat": t.get("seat"), "seat_label": who,
                        "text": words % {"title": t.get("title"), "who": who, "status": t.get("status"),
                                         "due": t.get("due_date")}})
    for t in stuck:
        again = t["status"] == "failed" and t.get("approval_required")
        _add("stuck", t, 'Unstick "%(title)s" · %(who)s, %(status)s.'
             + (' Say "ask me again" to approve another try.' if again else ""))
    for t in overdue:
        _add("overdue", t, 'Late: "%(title)s" · %(who)s, due %(due)s.')
    for t in approvals:
        _add("approval", t, 'Approve or reject "%(title)s" · %(who)s. It waits for your yes.')
    for d in drafts:
        if len(top) < 3:
            top.append({"kind": "goal_draft", "task_id": None, "run_id": d["run_id"], "seat": d["head_seat"],
                        "seat_label": _seat_words(d["head_seat"]),
                        "text": 'Check the goal draft "%s" (%d task%s): confirm or discard it.'
                                % (d["goal"], d["items"], "" if d["items"] == 1 else "s")})
    for t in due_today:
        _add("due_today", t, 'Due today: "%(title)s" · %(who)s.')
    for t in blocked:
        _add("blocked", t, 'Blocked: "%(title)s" · %(who)s is waiting on something.')
    for t in quiet:
        _add("quiet", t, 'Nudge "%(title)s" · %(who)s. It is %(status)s and nothing has happened on it for '
                         + "%d day%s." % (t["idle_days"], "" if t["idle_days"] == 1 else "s"))
    for t in to_verify:
        _add("verify", t, 'Check and verify "%(title)s" · %(who)s says it\'s done.')

    cap = _BRIEF_LIST_MAX
    return {
        "date": day_s,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "counts": {"shipped": len(shipped), "running": len(running), "stuck": len(stuck),
                   "blocked": len(blocked), "overdue": len(overdue), "due_today": len(due_today),
                   "waiting_approval": len(approvals), "goal_drafts": len(drafts), "to_verify": len(to_verify), "decided": len(decided),
                   "quiet": len(quiet), "decisions_waiting": len(asked), "decisions_to_revisit": len(recheck)},
        "top3": top,
        "shipped": [{**_brief_task(e), "status": e["status"], "shipped_as": e["to_status"]} for e in shipped[:cap]],
        "running": [_brief_task(t) for t in running[:cap]],
        "stuck": [_brief_task(t) for t in stuck[:cap]],
        "blocked": [_brief_task(t) for t in blocked[:cap]],
        "overdue": [_brief_task(t) for t in overdue[:cap]],
        "due_today": [_brief_task(t) for t in due_today[:cap]],
        "waiting_approval": [_brief_task(t) for t in approvals[:cap]],
        "goal_drafts": drafts,
        "to_verify": [_brief_task(t) for t in to_verify[:cap]],
        "decided": decided[:cap],
        "quiet": [dict(_brief_task(t), idle_days=t["idle_days"]) for t in quiet[:cap]],
        "decisions_waiting": [dl.public(d) for d in asked[:cap]],
        "decisions_to_revisit": [dl.public(d) for d in recheck[:cap]],
        # Only what shipped and what was decided is history. The rest is how
        # the board stands now, whatever day was asked for.
        "open_work_as_of": "now",
        "is_today": is_today,
        "source": "registry",
    }


def render_daily_brief(b: dict) -> str:
    """Plain-words text of a brief, for chat and scheduled sends."""
    c = b["counts"]
    lines = ["Daily brief for %s" % b["date"], ""]
    if b.get("is_today") is False:
        lines[1:1] = ["Shipped and decided are for that day. Everything else is how the board stands now."]
    if b["top3"]:
        lines.append("Top %d for you:" % len(b["top3"]))
        lines += ["%d. %s" % (i + 1, x["text"]) for i, x in enumerate(b["top3"])]
    else:
        lines.append("No task needs you right now." if c.get("decisions_waiting") else "Nothing needs you right now.")
    lines.append("")
    def _sec(label, key, extra=None):
        rows = b.get(key) or []   # cut to 25; the count is the whole number
        if not rows:
            return
        total = max(c.get(key, 0), len(rows))
        lines.append("%s (%d):" % (label, total))
        for r in rows[:10]:
            bit = (" · " + extra(r)) if extra and extra(r) else ""
            lines.append("- %s · %s%s" % (r.get("title"), r.get("seat_label") or r.get("seat"), bit))
        if total > 10:
            lines.append("- …and %d more" % (total - 10))
    today = b.get("is_today") is not False
    _sec("Shipped today" if today else "Shipped that day", "shipped", lambda r: "verified" if r.get("shipped_as") == "verified" else "done, not verified yet")
    _sec("Stuck", "stuck", lambda r: r.get("status"))
    _sec("Blocked", "blocked")
    _sec("Late", "overdue", lambda r: "due " + str(r.get("due_date")))
    _sec("Due today" if today else "Due that day", "due_today")
    _sec("Waiting for your approval", "waiting_approval")
    if b.get("goal_drafts"):
        lines.append("Goals waiting for you to confirm (%d):" % len(b["goal_drafts"]))
        for d in b["goal_drafts"][:10]:
            lines.append("- %s · %d task%s · /goal-confirm %s" % (d["goal"], d["items"], "" if d["items"] == 1 else "s", d["run_id"]))
    _sec("Done, waiting for you to verify", "to_verify")
    _sec("Running now", "running")
    _sec("Sitting still", "quiet", lambda r: "%s, nothing for %d day%s" % (
        r.get("status"), r["idle_days"], "" if r["idle_days"] == 1 else "s"))
    for label, key in (("Decisions waiting for your yes or no", "decisions_waiting"),
                       ("Decisions to look at again", "decisions_to_revisit")):
        rows = b.get(key) or []
        if rows:
            lines.append("%s (%d):" % (label, c.get(key, len(rows))))
            lines += ["- %s: %s · /decide %s" % (d["decision"], d["chosen"], d["decision_id"][:8]) if key == "decisions_waiting"
                      else "- %s: %s (set for %s)" % (d["decision"], d["chosen"], d["review_on"]) for d in rows[:10]]
            if len(rows) > 10:
                lines.append("- …and %d more" % (c.get(key, len(rows)) - 10))
    if b["decided"]:
        lines.append("You decided %s: %d approved, %d rejected." % (
            "today" if today else "that day",
            sum(1 for d in b["decided"] if d["decision"] == "approved"),
            sum(1 for d in b["decided"] if d["decision"] == "rejected")))
    if not any(c.values()):
        lines.append("The board is empty for this day.")
    lines.append("")
    lines.append("From the CEO board only: counts are reads, not guesses. Approve with /task-approve, verify with /task-verify.")
    return "\n".join(l for l in lines).rstrip()


# ---------- Type 1 approval gate (Stage 1: warn/observe only) ----------
# Warn mode is NOT enforcement: the hook observes every tool call and logs
# what it WOULD have stopped; nothing is blocked and tokens are never
# consumed in Stage 1. The hook decision lives in gate.py; this section
# owns the storage (tokens, audit, intents) and the ticket lifecycle.
#
# Argument VALUES are never stored or logged anywhere in this section —
# only SHA-256 hashes of the canonical arguments. A token authorizes one
# exact (tool, arguments) pair; anything else is a different call.

TOKEN_TTL_MINUTES = 30
BLOCK_TTL_MINUTES = 10   # Stage 2: a passkey approval in block mode

_GATE_HASH_RE = re.compile(r"^[0-9a-f]{64}$")


def canonical_args_hash(arguments: Any) -> Optional[str]:
    """SHA-256 hex of the canonical arguments, or None when unhashable.

    Canonical form: JSON, recursively sorted keys, UTF-8, no whitespace.
    The same arguments always hash the same way at mint time and at check
    time; key order does not matter, one changed value does. Non-dict
    arguments and non-JSON-serializable values hash to None (no ticket).
    """
    if not isinstance(arguments, dict):
        return None
    try:
        canonical = json.dumps(arguments, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    except (TypeError, ValueError):
        return None
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


_PREVIEW_STR = 400        # longest string shown whole; longer ones show head + tail
_PREVIEW_TOTAL = 6000     # whole preview budget
_PREVIEW_DEPTH = 12
def action_preview(tool_name: Optional[str], arguments: Any) -> Optional[str]:
    """Redacted canonical rendering of an exact action, for the owner.

    JSON {"tool", "arguments", "truncated"}: keys sorted, values whose key
    or content reads as a credential replaced by "[redacted]", long
    strings shown as head + "…[N chars hidden]…" + tail. ``truncated`` is
    true whenever anything was hidden, so every surface can say so — a
    long payload cannot silently push the dangerous part out of view.
    Returns None when there is no valid action."""
    if not isinstance(tool_name, str) or not tool_name.strip() or not isinstance(arguments, dict):
        return None
    try:
        try:
            from . import orchestration as o
        except ImportError:
            import orchestration as o
        is_secret_value, is_secret_key, redact = o._value_is_secret, o._is_secret_key, o.redact_secrets
    except Exception:
        is_secret_value = is_secret_key = lambda _x: False
        redact = lambda t: ("[redacted]", True)   # fail closed: hide, never store raw
    hidden = [False]

    def walk(v, depth):
        if depth > _PREVIEW_DEPTH:
            hidden[0] = True
            return "[nested too deep]"
        if isinstance(v, dict):
            out = {}
            for k in sorted(v, key=lambda x: str(x)):
                label = "[redacted key]" if is_secret_value(str(k)) else str(k)
                if label == "[redacted key]" or is_secret_key(k):
                    out[label] = "[redacted]"
                else:
                    out[label] = walk(v[k], depth + 1)
            return out
        if isinstance(v, (list, tuple)):
            return [walk(x, depth + 1) for x in v]
        if isinstance(v, str):
            v, _hit = redact(v)
            if len(v) > _PREVIEW_STR:
                hidden[0] = True
                half = _PREVIEW_STR // 2
                return "%s…[%d chars hidden]…%s" % (v[:half], len(v) - 2 * half, v[-half:])
            return v
        if v is None or isinstance(v, (bool, int, float)):
            return v
        return str(v)[:_PREVIEW_STR]

    body = walk(arguments, 0)
    text = json.dumps(body, sort_keys=True, ensure_ascii=False)
    if len(text) > _PREVIEW_TOTAL:
        hidden[0] = True
        text = json.dumps(text[:_PREVIEW_TOTAL] + "…[preview cut]", ensure_ascii=False)
        body = json.loads(text)
    return json.dumps({"tool": tool_name.strip(), "arguments": body, "truncated": hidden[0]},
                      sort_keys=True, ensure_ascii=False)


def confirm_code(args_hash: Optional[str]) -> Optional[str]:
    """Short code the owner types / the dashboard echoes to approve the
    exact action they were shown (first 8 hex of the args hash)."""
    return args_hash[:8] if isinstance(args_hash, str) and len(args_hash) >= 8 else None


def _action_pair(tool_name: Optional[str], arguments: Optional[dict]) -> tuple:
    """Validate a (tool_name, arguments) pair into (tool, hash) or
    (None, None). A pair is only an action when the tool name is a
    non-empty string and the arguments hash cleanly."""
    if not isinstance(tool_name, str) or not tool_name.strip():
        return None, None
    args_hash = canonical_args_hash(arguments)
    if args_hash is None:
        return None, None
    return tool_name.strip(), args_hash


@contextmanager
def _read_connect(db_path: Optional[str] = None, timeout: float = 1.0):
    """Read-only connection for gate checks. Never creates the file or
    its parent directory: a missing registry raises FileNotFoundError so
    the caller can report registry_unavailable instead of inventing an
    empty one. Short timeout so a locked registry fails fast instead of
    stalling the hook past the host's callback budget."""
    path = _resolve_db_path(db_path)
    if not path.exists():
        raise FileNotFoundError(f"task registry not found: {path}")
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=timeout)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


def token_row_is_live(row: dict, now: str) -> bool:
    """A stored token row counts as live only when every field checks
    out: status live, unused, unexpired, well-formed hash. A malformed
    row is treated as absent, never as authorization."""
    if not isinstance(row, dict):
        return False
    if row.get("status") != "live" or row.get("used_at"):
        return False
    tool = row.get("tool_name")
    args_hash = row.get("args_hash")
    if not isinstance(tool, str) or not tool.strip():
        return False
    if not isinstance(args_hash, str) or not _GATE_HASH_RE.fullmatch(args_hash):
        return False
    expires_at = row.get("expires_at")
    if not isinstance(expires_at, str):
        return False
    try:
        return datetime.fromisoformat(expires_at) > datetime.fromisoformat(now)
    except ValueError:
        return False


def _log_gate_decision_conn(
    conn: sqlite3.Connection,
    decision: str,
    tool_name: Optional[str] = None,
    args_hash: Optional[str] = None,
    task_id: Optional[str] = None,
    token_id: Optional[str] = None,
    approved_by: Optional[str] = None,
    actor: str = "gate",
    session_id: Optional[str] = None,
    reason: Optional[str] = None,
    mode: str = "warn",
    args_preview: Optional[str] = None,
    passkey: Optional[str] = None,
) -> None:
    conn.execute(
        """INSERT INTO gate_audit (at, decision, tool_name, args_hash, task_id,
               token_id, approved_by, actor, session_id, reason, mode, args_preview, passkey)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (datetime.now(timezone.utc).isoformat(), decision, tool_name, args_hash,
         task_id, token_id, approved_by, actor, session_id, reason, mode, args_preview, passkey),
    )


def log_gate_decision(
    decision: str,
    tool_name: Optional[str] = None,
    args_hash: Optional[str] = None,
    task_id: Optional[str] = None,
    token_id: Optional[str] = None,
    approved_by: Optional[str] = None,
    actor: str = "gate",
    session_id: Optional[str] = None,
    reason: Optional[str] = None,
    mode: str = "warn",
    db_path: Optional[str] = None,
    args_preview: Optional[str] = None,
    passkey: Optional[str] = None,
) -> None:
    """Append one gate_audit row. Never raises: audit logging must never
    break the call it observes. Raw argument values are never written —
    only the hash and, for reviewable rows, a redacted preview
    (action_preview: secrets masked, long strings cut)."""
    try:
        with _connect(db_path) as conn:
            _log_gate_decision_conn(
                conn, decision, tool_name, args_hash, task_id, token_id,
                approved_by, actor, session_id, reason, mode, args_preview, passkey,
            )
    except Exception:
        logger.exception("CEO Pack: gate audit write failed")
        return
    prune_gate_audit(db_path)


# The safety log keeps one year (owner's choice, Dec 30 2026). Before v0.8.0
# it kept every checked call and only ever grew.
GATE_AUDIT_DAYS = 365
_PRUNE_EVERY = 3600.0    # seconds between looks, per registry and process
_PRUNE_BATCH = 5000      # rows per look, so a checked call never waits long
_pruned_at: dict = {}


def prune_gate_audit(db_path: Optional[str] = None, now: Optional[datetime] = None, force: bool = False) -> int:
    """Drop safety-log rows older than GATE_AUDIT_DAYS, oldest first and at
    most _PRUNE_BATCH at a time; a backlog goes a batch per call. Nothing else
    is removed: approvals, tickets, history and observed results stay.
    Returns how many rows went. Never raises."""
    try:
        path = str(_resolve_db_path(db_path))
        tick = time.monotonic()
        if not force and tick - _pruned_at.get(path, -_PRUNE_EVERY) < _PRUNE_EVERY:
            return 0
        _pruned_at[path] = tick
        cutoff = ((now or datetime.now(timezone.utc)) - timedelta(days=GATE_AUDIT_DAYS)).isoformat()
        with _connect(db_path) as conn:
            gone = conn.execute("DELETE FROM gate_audit WHERE id IN (SELECT id FROM gate_audit WHERE at < ? "
                                "ORDER BY at LIMIT ?)", (cutoff, _PRUNE_BATCH)).rowcount
        if gone >= _PRUNE_BATCH:
            _pruned_at.pop(path, None)   # more is waiting: take the next batch on the next call
        return max(0, gone)
    except Exception:
        logger.debug("CEO Pack: safety log not trimmed", exc_info=True)
        return 0


# ---------- Seat isolation (review #29) ----------
#
# In "one profile per seat" mode every seat profile shares one registry.
# A seat profile's model-callable tools, its gate ticket matching and its
# observation recording only see tasks of the seat(s) bound to that
# profile. The head seat's profile sees everything. Owner surfaces (the
# dashboard, owner-typed slash commands) are not scoped. Single-profile
# mode is unchanged: one agent, nothing to isolate.

ALL_SEATS = None   # caller_seats() result meaning "no restriction"


def current_profile() -> str:
    """This process's Hermes profile name ("default" for the root home)."""
    home = _hermes_home()
    try:
        if home.parent.name == "profiles":
            return home.name
        if home.resolve() == _root_home().resolve():
            return "default"
    except OSError:
        pass
    return home.name or "default"


def caller_seats(db_path: Optional[str] = None) -> Optional[frozenset]:
    """Seats whose tasks and tickets this profile may see and use.

    ``None`` means all (single-profile mode, or the head seat's profile).
    Otherwise the seats bound to this profile, possibly empty: a profile
    bound to no seat sees no tasks and matches no tickets (fail closed).
    An unreadable seat map also fails closed."""
    if not shared_registry_on():
        return ALL_SEATS
    try:
        try:
            from . import seat_profiles as sp, orchestration as o
        except ImportError:
            import seat_profiles as sp
            import orchestration as o
        bindings = sp.load(db_path)
        head = o.get_head_seat()
    except Exception:
        logger.exception("CEO Pack: seat map unreadable; this profile sees no seat's tasks")
        return frozenset()
    me = current_profile()
    seats = frozenset(seat for seat, prof in bindings.items() if prof == me)
    if head in seats:
        return ALL_SEATS
    return seats


def seat_visible(task: Optional[dict], seats: Optional[frozenset]) -> bool:
    """Can a caller scoped to *seats* see *task*?"""
    if seats is ALL_SEATS:
        return task is not None
    return bool(task) and task.get("seat") in seats


def _seat_clause(seats: Optional[frozenset], column: str = "t.seat") -> tuple:
    """SQL fragment + params restricting rows to *seats* (empty = nothing)."""
    if seats is ALL_SEATS:
        return "", ()
    if not seats:
        return " AND 0", ()
    ordered = tuple(sorted(seats))
    return " AND %s IN (%s)" % (column, ",".join("?" * len(ordered))), ordered


# ---------- Signed tickets (review #14, partial mitigation) ----------
#
# Every ticket row carries an HMAC-SHA256 over its approval fields, keyed
# by a 32-byte secret in ``ticket.key``. A row written straight into the
# registry with sqlite3 (the forgery in review #14) has no valid signature
# and never authorizes. This only helps while the agent cannot read the
# key: by default the key sits next to the registry (same reach as the
# DB); set CEO_PACK_TICKET_KEY_FILE to a path the agent's tools cannot
# read for the mitigation to mean anything. See docs/SECURITY.md.

TICKET_KEY_ENV = "CEO_PACK_TICKET_KEY_FILE"
TICKET_KEY_NAME = "ticket.key"
_TICKET_KEY_BYTES = 32
_SIGNED_FIELDS = ("token_id", "task_id", "tool_name", "args_hash",
                  "approved_by", "approved_at", "expires_at", "minted_via")


def _conn_db_path(conn: sqlite3.Connection) -> Optional[str]:
    """The file behind an open registry connection (for locating the key)."""
    try:
        for row in conn.execute("PRAGMA database_list").fetchall():
            if row[1] == "main" and row[2]:
                return row[2]
    except sqlite3.Error:
        pass
    return None


def ticket_key_path(db_path: Optional[str] = None) -> Path:
    env = os.environ.get(TICKET_KEY_ENV)
    if env:
        return Path(env)
    return _resolve_db_path(db_path).parent / TICKET_KEY_NAME


def _load_ticket_key(db_path: Optional[str] = None, create: bool = False) -> Optional[bytes]:
    """The signing key, or None when it is missing / unreadable / short.
    ``create`` makes a new owner-only key when none exists (minting only)."""
    path = ticket_key_path(db_path)
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        if not create:
            return None
        # Write the whole key to a private temp file, then link it into
        # place: a concurrent reader sees either no key or the full key,
        # never an empty file, and a lost race adopts the winner's key.
        import tempfile
        tmp = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".ticket-", dir=str(path.parent))
            try:
                os.write(fd, os.urandom(_TICKET_KEY_BYTES))
            finally:
                os.close(fd)
            os.chmod(tmp, 0o600)
            try:
                os.link(tmp, str(path))
            except FileExistsError:
                pass   # lost the race: use theirs
            except OSError:
                # No hard links on this filesystem: exclusive create instead.
                try:
                    kfd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                except FileExistsError:
                    kfd = None
                if kfd is not None:
                    try:
                        os.write(kfd, Path(tmp).read_bytes())
                    finally:
                        os.close(kfd)
        except OSError:
            logger.exception("CEO Pack: cannot create the ticket key")
            return None
        finally:
            if tmp:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
        return _load_ticket_key(db_path, create=False)
    except OSError:
        return None
    return data if len(data) >= _TICKET_KEY_BYTES else None


def _ticket_signature(key: bytes, row: dict) -> str:
    msg = "\x1f".join("" if row.get(f) is None else str(row.get(f)) for f in _SIGNED_FIELDS)
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).hexdigest()


def ticket_signature_state(row: dict, db_path: Optional[str] = None, key: Optional[bytes] = None) -> str:
    """``ok`` | ``unsigned`` | ``forged`` | ``no_key``. Only ``ok`` authorizes."""
    sig = row.get("signature") if isinstance(row, dict) else None
    if not isinstance(sig, str) or not sig:
        return "unsigned"
    if key is None:
        key = _load_ticket_key(db_path)
    if key is None:
        return "no_key"
    return "ok" if hmac.compare_digest(sig, _ticket_signature(key, row)) else "forged"


def _mint_token_conn(
    conn: sqlite3.Connection,
    task_id: str,
    tool_name: str,
    args_hash: str,
    approved_by: str,
    minted_via: str,
    ttl_minutes: int = TOKEN_TTL_MINUTES,
    passkey: Optional[dict] = None,
) -> Optional[str]:
    """Insert a token row (or return the live one) inside an open
    transaction. Returns the token_id, or None when the inputs are
    invalid. Idempotent per (task, tool, args): re-minting the same
    action while a live token exists returns the existing token id.

    ``passkey`` (Stage 2): the checked owner passkey approval from
    ``take_passkey_approval`` — {credential_id, payload, response}. The
    ticket then carries it, and expires when the signed payload says."""
    if not isinstance(tool_name, str) or not tool_name.strip():
        return None
    if not isinstance(args_hash, str) or not _GATE_HASH_RE.fullmatch(args_hash):
        return None
    if not isinstance(approved_by, str) or not approved_by.strip():
        return None
    now = datetime.now(timezone.utc).isoformat()
    row = conn.execute(
        """SELECT token_id FROM approval_tokens
           WHERE task_id = ? AND tool_name = ? AND args_hash = ?
           AND status = 'live' AND used_at IS NULL AND expires_at > ?""",
        (task_id, tool_name, args_hash, now),
    ).fetchone()
    if row:
        full = conn.execute("SELECT * FROM approval_tokens WHERE token_id = ?",
                            (row["token_id"],)).fetchone()
        if full and ticket_signature_state(dict(full), _conn_db_path(conn)) == "ok" \
                and (passkey is None or full["passkey_cred"]):
            return row["token_id"]
        # An unsigned / forged live row for this exact action: revoke it so
        # the owner's fresh approval mints a real, signed ticket instead.
        conn.execute("UPDATE approval_tokens SET status = 'revoked' WHERE token_id = ?",
                     (row["token_id"],))
    key = _load_ticket_key(_conn_db_path(conn), create=True)
    if key is None:
        logger.error("CEO Pack: no ticket key; refusing to mint an unsigned ticket")
        return None
    token_id = str(uuid.uuid4())
    expires_at = (datetime.now(timezone.utc) + timedelta(minutes=ttl_minutes)).isoformat()
    pk_cred = pk_payload = pk_proof = None
    if passkey is not None:
        pl = passkey.get("payload") or {}
        if pl.get("task_id") != task_id or pl.get("tool_name") != tool_name \
                or pl.get("args_hash") != args_hash or not isinstance(pl.get("expires_at"), str):
            logger.error("CEO Pack: passkey approval doesn't match the ticket; not minting")
            return None
        expires_at = pl["expires_at"]
        pk_cred = passkey.get("credential_id")
        pk_payload = json.dumps(pl, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        pk_proof = json.dumps(passkey.get("response"), sort_keys=True, separators=(",", ":"))
    signature = _ticket_signature(key, {
        "token_id": token_id, "task_id": task_id, "tool_name": tool_name,
        "args_hash": args_hash, "approved_by": approved_by, "approved_at": now,
        "expires_at": expires_at, "minted_via": minted_via,
    })
    conn.execute(
        """INSERT INTO approval_tokens (token_id, task_id, tool_name, args_hash,
               approved_by, approved_at, expires_at, used_at, status, minted_via, signature,
               passkey_cred, passkey_payload, passkey_proof)
           VALUES (?, ?, ?, ?, ?, ?, ?, NULL, 'live', ?, ?, ?, ?, ?)""",
        (token_id, task_id, tool_name, args_hash, approved_by, now, expires_at, minted_via, signature,
         pk_cred, pk_payload, pk_proof),
    )
    _log_gate_decision_conn(
        conn, decision="token_minted", tool_name=tool_name, args_hash=args_hash,
        task_id=task_id, token_id=token_id, approved_by=approved_by,
        actor=approved_by, reason=None, mode="warn",
    )
    return token_id


def mint_approval_token(
    task_id: str,
    tool_name: str,
    arguments: dict,
    approved_by: str,
    minted_via: str,
    db_path: Optional[str] = None,
    ttl_minutes: int = TOKEN_TTL_MINUTES,
) -> Optional[str]:
    """Mint a one-time approval ticket for one exact action. Returns the
    token_id, or None when the inputs are invalid. Never raises."""
    args_hash = canonical_args_hash(arguments)
    if args_hash is None:
        return None
    try:
        with _connect(db_path) as conn:
            return _mint_token_conn(conn, task_id, tool_name, args_hash, approved_by, minted_via, ttl_minutes)
    except Exception:
        logger.exception("CEO Pack: token mint failed")
        return None


def get_live_token(
    task_id: str,
    tool_name: str,
    args_hash: str,
    db_path: Optional[str] = None,
) -> Optional[dict]:
    """The live token for one exact (task, tool, args), or None. Used by
    approve callers to report whether a ticket was minted. Never raises."""
    try:
        with _read_connect(db_path) as conn:
            row = conn.execute(
                """SELECT * FROM approval_tokens
                   WHERE task_id = ? AND tool_name = ? AND args_hash = ?
                   AND status = 'live' AND used_at IS NULL""",
                (task_id, tool_name, args_hash),
            ).fetchone()
    except Exception:
        return None
    if not row:
        return None
    d = dict(row)
    if token_row_is_live(d, datetime.now(timezone.utc).isoformat()) \
            and ticket_signature_state(d, db_path) == "ok":
        return d
    return None


def find_live_token(
    tool_name: str,
    args_hash: str,
    db_path: Optional[str] = None,
    timeout: float = 1.0,
    seats: Optional[frozenset] = ALL_SEATS,
) -> Optional[dict]:
    """The first live token matching one exact (tool, args) call, or None.
    See find_live_tokens."""
    return next(iter(find_live_tokens(tool_name, args_hash, db_path, timeout, seats)), None)


def find_live_tokens(
    tool_name: str,
    args_hash: str,
    db_path: Optional[str] = None,
    timeout: float = 1.0,
    seats: Optional[frozenset] = ALL_SEATS,
) -> list[dict]:
    """Every live token matching one exact (tool, args) call.

    Used by the gate hook. Raises sqlite3.Error / FileNotFoundError when
    the registry cannot be read, so the caller can tell "no ticket" apart
    from "registry unavailable". Malformed rows are skipped, never treated
    as authorization."""
    if not isinstance(tool_name, str) or not tool_name.strip():
        return []
    if not isinstance(args_hash, str) or not _GATE_HASH_RE.fullmatch(args_hash):
        return []
    # A ticket only authorizes while its task is still in an executable
    # state (approved / assigned / running). A task that failed, completed,
    # was verified or rejected never lends its ticket to a later call.
    # Review #29: a seat profile only matches its own seat's tickets.
    seat_sql, seat_params = _seat_clause(seats)
    with _read_connect(db_path, timeout=timeout) as conn:
        rows = conn.execute(
            """SELECT a.* FROM approval_tokens a
               JOIN tasks t ON t.id = a.task_id
               WHERE a.tool_name = ? AND a.args_hash = ?
               AND a.status = 'live' AND a.used_at IS NULL
               AND t.status IN (%s)%s""" % (",".join("?" * len(_TICKET_USABLE_STATUSES)), seat_sql),
            (tool_name, args_hash, *_TICKET_USABLE_STATUSES, *seat_params),
        ).fetchall()
    now = datetime.now(timezone.utc).isoformat()
    key = _load_ticket_key(db_path) if rows else None
    # Review #14: only a ticket signed with the owner's key counts.
    return [d for d in map(dict, rows)
            if token_row_is_live(d, now) and ticket_signature_state(d, db_path, key) == "ok"]


def list_tokens_for_tool(
    tool_name: str,
    db_path: Optional[str] = None,
    timeout: float = 1.0,
    seats: Optional[frozenset] = ALL_SEATS,
) -> list[dict]:
    """All token rows for one tool (any status/hash), newest first. Used
    by the gate hook to tell "ticket exists but the call changed" apart
    from "no ticket at all". Raises on registry errors, like
    find_live_token. Rows are returned as-is; the caller validates them."""
    if not isinstance(tool_name, str) or not tool_name.strip():
        return []
    with _read_connect(db_path, timeout=timeout) as conn:
        if seats is ALL_SEATS:
            rows = conn.execute(
                "SELECT * FROM approval_tokens WHERE tool_name = ? ORDER BY approved_at DESC",
                (tool_name,),
            ).fetchall()
        else:
            seat_sql, seat_params = _seat_clause(seats)
            rows = conn.execute(
                "SELECT a.* FROM approval_tokens a JOIN tasks t ON t.id = a.task_id "
                "WHERE a.tool_name = ?%s ORDER BY a.approved_at DESC" % seat_sql,
                (tool_name, *seat_params),
            ).fetchall()
    return [dict(r) for r in rows]


def token_status_for(tool_name: str, arguments: Any, db_path: Optional[str] = None) -> str:
    """Advisory ticket state for one exact (tool, args): live | used |
    expired | none. Advisory only — never enforcement, never raises. A
    revoked ticket counts as none: it authorizes nothing and was not
    merely spent or timed out."""
    args_hash = canonical_args_hash(arguments)
    if args_hash is None or not isinstance(tool_name, str) or not tool_name.strip():
        return "none"
    try:
        rows = list_tokens_for_tool(tool_name, db_path)
    except Exception:
        return "none"
    now = datetime.now(timezone.utc).isoformat()
    seen_used = seen_expired = False
    for row in rows:
        if row.get("args_hash") != args_hash:
            continue
        if row.get("status") == "revoked":
            continue
        if token_row_is_live(row, now):
            if ticket_signature_state(row, db_path) == "ok":
                return "live"
            continue   # review #14: an unsigned / forged row is no ticket
        if row.get("used_at"):
            seen_used = True
        else:
            seen_expired = True
    if seen_used:
        return "used"
    if seen_expired:
        return "expired"
    return "none"


def _revoke_tokens_for_task_conn(
    conn: sqlite3.Connection,
    task_id: str,
    actor: str,
) -> int:
    """Revoke a task's live tokens inside an open transaction. Returns
    the number revoked. Called when a task is rejected: a revoked ticket
    never authorizes. Audit rows record each revocation."""
    rows = conn.execute(
        """SELECT token_id, tool_name, args_hash, approved_by FROM approval_tokens
           WHERE task_id = ? AND status = 'live' AND used_at IS NULL""",
        (task_id,),
    ).fetchall()
    count = 0
    for row in rows:
        conn.execute(
            "UPDATE approval_tokens SET status = 'revoked' WHERE token_id = ?",
            (row["token_id"],),
        )
        _log_gate_decision_conn(
            conn, decision="token_revoked", tool_name=row["tool_name"],
            args_hash=row["args_hash"], task_id=task_id,
            token_id=row["token_id"], approved_by=row["approved_by"],
            actor=actor, reason="token_revoked", mode="warn",
        )
        count += 1
    return count


def revoke_tokens_for_task(task_id: str, actor: str, db_path: Optional[str] = None) -> int:
    """Revoke a task's live tokens. Returns the number revoked. Never raises."""
    try:
        with _connect(db_path) as conn:
            return _revoke_tokens_for_task_conn(conn, task_id, actor)
    except Exception:
        logger.exception("CEO Pack: token revoke failed")
        return 0


def get_gate_decisions(limit: int = 50, db_path: Optional[str] = None) -> list[dict]:
    """Newest gate_audit rows first. Raises when the registry cannot be
    read; the dashboard maps that to 503."""
    with _read_connect(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM gate_audit ORDER BY at DESC, id DESC LIMIT ?",
            (max(0, int(limit)),),
        ).fetchall()
    return [dict(r) for r in rows]


# ---------- Observed results and owner verification (review #21) ----------

_OBSERVABLE_STATUSES = ("approved", "assigned", "running", "completed")
_OBS_STATUSES = frozenset({"success", "error", "blocked", "needs_approval", "unknown"})


def record_observation(tool_name: str, args_hash: str, status: str,
                       session_id: Optional[str] = None, db_path: Optional[str] = None,
                       seats: Optional[frozenset] = ALL_SEATS) -> Optional[str]:
    """Store what the host saw when a task's recorded action actually ran.
    Returns the matched task id, or None when no task records this exact
    call (nothing is stored then)."""
    if not tool_name or not args_hash:
        return None
    status = status if status in _OBS_STATUSES else "unknown"
    with _connect(db_path) as conn:
        # Review #29: a seat profile's calls are evidence only for its own
        # seat's tasks, never for another seat's.
        seat_sql, seat_params = _seat_clause(seats, column="seat")
        row = conn.execute(
            "SELECT id FROM tasks WHERE action_tool = ? AND action_args_hash = ? "
            "AND status IN (?,?,?,?)%s ORDER BY updated_at DESC LIMIT 1" % seat_sql,
            (tool_name, args_hash) + _OBSERVABLE_STATUSES + seat_params).fetchone()
        if not row:
            return None
        conn.execute(
            "INSERT INTO tool_observations (at, task_id, tool_name, args_hash, session_id, status) "
            "VALUES (?,?,?,?,?,?)",
            (datetime.now(timezone.utc).isoformat(), row["id"], tool_name, args_hash,
             str(session_id)[:200] if session_id else None, status))
        task_id = row["id"]
    # A request the gate made exists only for this call: it ends with it.
    t = get_task(task_id, db_path=db_path) or {}
    if t.get("status") == "running" and _from_gate(t):
        ok = status in ("success", "unknown")
        update_task_status(task_id, "completed" if ok else "failed", actor="gate", db_path=db_path,
                           note="The approved call ran." if status == "success" else
                           "The approved call ran; its outcome couldn't be read." if ok else
                           "The approved call ran and reported: %s." % status)
    return task_id


def get_observations(task_id: str, db_path: Optional[str] = None) -> list[dict]:
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM tool_observations WHERE task_id = ? ORDER BY id DESC", (task_id,)).fetchall()
    return [dict(r) for r in rows]


def verify_task(task_id: str, actor: str, note: Optional[str] = None,
                db_path: Optional[str] = None) -> dict:
    """completed -> verified, owner surfaces only (/task-verify, dashboard).

    Evidence rule: a task that records an exact action needs a host
    observation of that action — success verifies; error/blocked refuses;
    no observation refuses; an unreadable outcome verifies as
    observed_unreadable (the owner looked at it). A task with no recorded
    action can only be owner_attested. Returns {"ok", "reason", "evidence"}.
    """
    with _connect(db_path, immediate=True) as conn:
        task = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if not task:
            return {"ok": False, "reason": "not_found", "evidence": None}
        if task["status"] != "completed":
            return {"ok": False, "reason": "not_completed", "evidence": None}
        evidence = "owner_attested"
        if task["action_tool"] and task["action_args_hash"]:
            obs = conn.execute(
                "SELECT status FROM tool_observations WHERE task_id = ? AND tool_name = ? AND args_hash = ? "
                "ORDER BY id DESC LIMIT 1",
                (task_id, task["action_tool"], task["action_args_hash"])).fetchone()
            if obs is None:
                return {"ok": False, "reason": "action_not_observed", "evidence": None}
            if obs["status"] == "success":
                evidence = "observed_success"
            elif obs["status"] == "unknown":
                evidence = "observed_unreadable"
            else:
                return {"ok": False, "reason": "observed_" + obs["status"], "evidence": None}
        now = datetime.now(timezone.utc).isoformat()
        cur = conn.execute(
            "UPDATE tasks SET status = 'verified', updated_at = ? WHERE id = ? AND status = 'completed'",
            (now, task_id))
        if cur.rowcount != 1:
            return {"ok": False, "reason": "moved", "evidence": None}
        text = "evidence: " + evidence + ((" — " + note.strip()[:500]) if note and note.strip() else "")
        conn.execute(
            "INSERT INTO task_history (task_id, from_status, to_status, actor, note, at) VALUES (?,?,?,?,?,?)",
            (task_id, "completed", "verified", str(actor)[:80], _redact(text), now))
        return {"ok": True, "reason": "verified", "evidence": evidence}


# ---------- Ticket use: session binding and single use (review #19) ----------

_NO_SESSION = ""


def note_token_match(token_id: str, session_id: Optional[str], db_path: Optional[str] = None) -> str:
    """Record that a live ticket matched a call, atomically. Returns:

    - ``first``: first matched use; the ticket is now bound to this session;
    - ``repeat``: matched again in the same session — single use means
      Stage 2 would have spent it on the first match;
    - ``other_session``: matched from a different session than the one it
      is bound to;
    - ``gone``: the ticket is no longer live.

    Warn mode only; the gate reports the last three as would_block.
    A host that passes no session id is one "no session" session."""
    sess = str(session_id)[:200] if session_id else _NO_SESSION
    now = datetime.now(timezone.utc).isoformat()
    with _connect(db_path, immediate=True) as conn:
        row = conn.execute(
            "SELECT status, used_at, bound_session, first_matched_at FROM approval_tokens WHERE token_id = ?",
            (token_id,)).fetchone()
        if not row or row["status"] != "live" or row["used_at"]:
            return "gone"
        if row["first_matched_at"] is None:
            cur = conn.execute(
                "UPDATE approval_tokens SET bound_session = ?, first_matched_at = ? "
                "WHERE token_id = ? AND first_matched_at IS NULL", (sess, now, token_id))
            return "first" if cur.rowcount == 1 else "repeat"
        return "repeat" if (row["bound_session"] or _NO_SESSION) == sess else "other_session"


def consume_token(token_id: str, session_id: Optional[str] = None, db_path: Optional[str] = None,
                  seats: Optional[frozenset] = ALL_SEATS) -> bool:
    """Stage 2 single-use step: spend a live, unexpired ticket exactly once.

    One compare-and-set UPDATE in an IMMEDIATE transaction; True only for
    the caller whose UPDATE changed the row. A ticket bound to a session
    can only be spent from that session. Only block mode calls it."""
    sess = str(session_id)[:200] if session_id else _NO_SESSION
    now = datetime.now(timezone.utc).isoformat()
    with _connect(db_path, immediate=True) as conn:
        row = conn.execute("SELECT * FROM approval_tokens WHERE token_id = ?", (token_id,)).fetchone()
        if not row or ticket_signature_state(dict(row), db_path) != "ok":
            return False   # review #14: a forged or unsigned ticket is never spent
        if seats is not ALL_SEATS:
            owner = conn.execute("SELECT seat FROM tasks WHERE id = ?", (row["task_id"],)).fetchone()
            if not owner or owner["seat"] not in seats:
                return False   # review #29: another seat's ticket
        cur = conn.execute(
            """UPDATE approval_tokens SET used_at = ?, status = 'used',
                   bound_session = COALESCE(bound_session, ?), first_matched_at = COALESCE(first_matched_at, ?)
               WHERE token_id = ? AND status = 'live' AND used_at IS NULL AND expires_at > ?
                 AND (bound_session IS NULL OR bound_session = ?)
                 AND task_id IN (SELECT id FROM tasks WHERE status IN (%s))"""
            % ",".join("?" * len(_TICKET_USABLE_STATUSES)),
            (now, sess, now, token_id, now, sess, *_TICKET_USABLE_STATUSES))
        return cur.rowcount == 1


# ---------- Requests the gate makes for the owner (Stage 2, part 3) ----------

GATE_REQUESTS_MAX = 20          # open at once: a looping agent can't flood the owner
GATE_REASK_MINUTES = 60         # after a no, the same call isn't asked again for this long
GATE_RUN_GOAL = "Calls the safety check paused"


def _from_gate(task: dict) -> bool:
    meta = task.get("metadata")
    return isinstance(meta, dict) and meta.get("source") == "gate"


def request_gate_approval(tool_name: str, arguments: Any, seat: str, title: str,
                          seats: Optional[frozenset] = ALL_SEATS, db_path: Optional[str] = None) -> dict:
    """Record one blocked call as a Type 1 task waiting for the owner.
    ``seats``: whose approvals the caller can use (caller_seats).
    Returns {"state", "task_id"}; state is

    - ``asked``: a new request;
    - ``waiting``: this exact call is already waiting for the owner;
    - ``rejected``: the owner said no to this exact call recently;
    - ``full``: too many gate requests are open;
    - ``unrecordable``: no tool name, or arguments that can't be hashed."""
    tool, args_hash = _action_pair(tool_name, arguments)
    if tool is None:
        return {"state": "unrecordable", "task_id": None}
    since = (datetime.now(timezone.utc) - timedelta(minutes=GATE_REASK_MINUTES)).isoformat()
    mine = "metadata LIKE '%\"source\": \"gate\"%'"
    names = [] if seats is None else sorted(seats)
    whose = "1" if seats is None else "seat IN (%s)" % ", ".join("?" * len(names))
    with _connect(db_path, immediate=True) as conn:
        row = conn.execute(
            "SELECT id FROM tasks WHERE action_tool = ? AND action_args_hash = ? AND %s "
            "AND status = 'proposed' AND approval_required = 1" % whose, (tool, args_hash, *names)).fetchone()
        if row:
            return {"state": "waiting", "task_id": row["id"]}
        row = conn.execute(
            "SELECT id FROM tasks WHERE action_tool = ? AND action_args_hash = ? AND %s "
            "AND status = 'rejected' AND updated_at > ?" % whose, (tool, args_hash, *names, since)).fetchone()
        if row:
            return {"state": "rejected", "task_id": row["id"]}
        if conn.execute("SELECT COUNT(*) FROM tasks WHERE status = 'proposed' AND " + mine).fetchone()[0] \
                >= GATE_REQUESTS_MAX:
            return {"state": "full", "task_id": None}
        run = conn.execute("SELECT run_id FROM task_runs WHERE goal = ? ORDER BY created_at LIMIT 1",
                           (GATE_RUN_GOAL,)).fetchone()
        run_id = run["run_id"] if run else _insert_run_conn(conn, GATE_RUN_GOAL, seat)
        task_id = _insert_task_conn(
            conn, run_id, seat, title, description="The safety check paused this call. Approve it with your "
            "passkey and the agent can do it once, or reject it.", approval_required=True,
            metadata={"source": "gate"}, tool_name=tool, arguments=arguments)
    return {"state": "asked", "task_id": task_id}


def gate_request_started(task_id: str, owner: str, db_path: Optional[str] = None) -> None:
    """The gate let the approved call run. A request the gate made moves to
    running; any other task keeps the status its own workflow gave it."""
    t = get_task(task_id, db_path=db_path) or {}
    if t.get("status") == "approved" and _from_gate(t):
        if try_assign_task(task_id, owner, actor="gate", db_path=db_path)[0] == "assigned":
            update_task_status(task_id, "running", actor="gate", note="The approved call is running.", db_path=db_path)


def gate_dry_run(days: int = 7, db_path: Optional[str] = None) -> dict:
    """What block mode would have paused: the last *days* of warn-mode
    ``would_block`` rows, grouped by tool. CEO Pack's own tools are left
    out, because block mode never pauses them."""
    try:
        from .gate import _OWN_TOOLS as own
    except ImportError:
        from gate import _OWN_TOOLS as own
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    with _read_connect(db_path) as conn:
        rows = conn.execute(
            "SELECT tool_name AS tool, COUNT(*) AS count, MAX(at) AS last_at FROM gate_audit "
            "WHERE decision = 'would_block' AND at >= ? AND tool_name IS NOT NULL AND tool_name != '' "
            "GROUP BY tool_name ORDER BY count DESC, tool_name", (since,)).fetchall()
    tools = [dict(r) for r in rows if r["tool"] not in own]
    return {"days": days, "total": sum(t["count"] for t in tools), "tools": tools}


def low_risk_tools(signed: list, days: int = 7, db_path: Optional[str] = None) -> list:
    """The dashboard's low-risk list: Hermes' own low-risk tools, connector
    lookups the gate stopped (or would have) lately, and what the owner
    already signed (action_kinds.low_risk_rows)."""
    try:
        from .action_kinds import low_risk_rows
    except ImportError:
        from action_kinds import low_risk_rows
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    with _read_connect(db_path) as conn:
        seen = [r["tool_name"] for r in conn.execute(
            "SELECT tool_name, COUNT(*) AS n FROM gate_audit WHERE decision IN ('would_block', 'blocked') AND at >= ? "
            "AND tool_name IS NOT NULL GROUP BY tool_name ORDER BY n DESC, tool_name LIMIT 200", (since,)).fetchall()]
    return low_risk_rows(signed, seen)


# ---------- Hermes Kanban links (v0.7 phase 1) ----------

# archived: the owner took the card off Hermes' board. The task can get a new one.
KANBAN_STATUSES = ("created", "running", "blocked", "done", "archived")


def link_kanban(kanban_task_id: str, *, board: Optional[str] = None, ceo_task_id: Optional[str] = None,
                run_id: Optional[str] = None, kind: str = "task", assignee: Optional[str] = None,
                db_path: Optional[str] = None) -> bool:
    """Record a card the host created for a CEO Pack task (or a run's
    brief card). Idempotent per kanban_task_id; an existing link keeps
    its status. Returns True when a new link was written."""
    if not kanban_task_id or kind not in ("task", "brief"):
        return False
    now = datetime.now(timezone.utc).isoformat()
    with _connect(db_path, immediate=True) as conn:
        if conn.execute("SELECT 1 FROM kanban_links WHERE kanban_task_id = ?", (kanban_task_id,)).fetchone():
            return False
        conn.execute(
            "INSERT INTO kanban_links (kanban_task_id, board, ceo_task_id, run_id, kind, assignee, status, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, 'created', ?, ?)",
            (str(kanban_task_id), board, ceo_task_id, run_id, kind, assignee, now, now))
        cur = conn.execute("SELECT status FROM tasks WHERE id = ?", (ceo_task_id,)).fetchone() if ceo_task_id else None
        if cur:
            _log_history(conn, ceo_task_id, cur[0], cur[0], "hermes-kanban",
                         "On Hermes Kanban as card %s%s" % (kanban_task_id, " (board %s)" % board if board else ""))
    return True


def get_kanban_link(kanban_task_id: str, db_path: Optional[str] = None) -> Optional[dict]:
    with _connect(db_path) as conn:
        row = conn.execute("SELECT * FROM kanban_links WHERE kanban_task_id = ?", (str(kanban_task_id),)).fetchone()
    return dict(row) if row else None


def set_kanban_status(kanban_task_id: str, status: str, db_path: Optional[str] = None) -> bool:
    if status not in KANBAN_STATUSES:
        raise ValueError("Invalid kanban status: %s" % status)
    now = datetime.now(timezone.utc).isoformat()
    with _connect(db_path, immediate=True) as conn:
        cur = conn.execute("UPDATE kanban_links SET status = ?, updated_at = ? WHERE kanban_task_id = ?",
                           (status, now, str(kanban_task_id)))
        return cur.rowcount > 0


def live_kanban_links(run_id: Optional[str] = None, limit: int = 500, db_path: Optional[str] = None) -> list:
    """Cards still in play, plus finished ones whose task never heard about
    it. Oldest news first."""
    where, params = "", []
    if run_id:
        where, params = " AND k.run_id = ?", [run_id]
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT k.* FROM kanban_links k LEFT JOIN tasks t ON t.id = k.ceo_task_id "
            "WHERE (k.status IN ('created', 'running', 'blocked') "
            "       OR (k.status = 'done' AND t.status IN ('assigned', 'running', 'blocked')))" + where +
            " ORDER BY k.updated_at LIMIT ?", (*params, int(limit))).fetchall()
    return [dict(r) for r in rows]


def kanban_links_for_tasks(task_ids, db_path: Optional[str] = None) -> dict:
    """{ceo_task_id: link} for the given tasks (latest card wins)."""
    ids = [t for t in (task_ids or []) if t]
    if not ids:
        return {}
    out = {}
    with _connect(db_path) as conn:
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            rows = conn.execute(
                "SELECT * FROM kanban_links WHERE ceo_task_id IN (%s) ORDER BY created_at" % ",".join("?" * len(chunk)),
                chunk).fetchall()
            for r in rows:
                out[r["ceo_task_id"]] = dict(r)
    return out


def _confirm_cards_conn(conn: sqlite3.Connection, run_id: str, digests: dict, actor: str) -> None:
    now = datetime.now(timezone.utc).isoformat()
    for key, digest in digests.items():
        conn.execute(
            "INSERT INTO board_confirmations (card_key, run_id, digest, confirmed_by, confirmed_at) VALUES (?, ?, ?, ?, ?)"
            " ON CONFLICT(card_key) DO UPDATE SET run_id = excluded.run_id, digest = excluded.digest,"
            " confirmed_by = excluded.confirmed_by, confirmed_at = excluded.confirmed_at",
            (key, run_id, digest, actor, now))


def confirm_cards(run_id: str, digests: dict, actor: str, db_path: Optional[str] = None) -> None:
    """Owner surfaces only: record that the owner read and confirmed these
    exact cards ({card key: digest}). Assignment only; approves no action."""
    with _connect(db_path, immediate=True) as conn:
        _confirm_cards_conn(conn, run_id, digests, actor)


def note_board_request(run_id: str, board: Optional[str], waiting: bool, db_path: Optional[str] = None) -> None:
    """Remember, or forget, that a run waits for the owner to confirm its cards."""
    with _connect(db_path, immediate=True) as conn:
        if waiting:
            conn.execute("INSERT INTO board_requests (run_id, board, asked_at) VALUES (?, ?, ?) ON CONFLICT(run_id) "
                         "DO UPDATE SET board = excluded.board", (run_id, board, datetime.now(timezone.utc).isoformat()))
        else:
            conn.execute("DELETE FROM board_requests WHERE run_id = ?", (run_id,))


def board_requests(limit: int = 20, db_path: Optional[str] = None) -> list[dict]:
    with _connect(db_path) as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM board_requests ORDER BY asked_at DESC LIMIT ?", (int(limit),)).fetchall()]


def confirmed_cards(run_id: str, db_path: Optional[str] = None) -> dict:
    """{card key: digest} the owner confirmed for a run."""
    with _connect(db_path) as conn:
        rows = conn.execute("SELECT card_key, digest FROM board_confirmations WHERE run_id = ?", (run_id,)).fetchall()
    return {r["card_key"]: r["digest"] for r in rows}


def kanban_links_for_run(run_id: str, db_path: Optional[str] = None) -> list:
    with _connect(db_path) as conn:
        rows = conn.execute("SELECT * FROM kanban_links WHERE run_id = ? ORDER BY created_at", (run_id,)).fetchall()
    return [dict(r) for r in rows]


# ---------- Owner passkeys (Stage 2, part 1) ----------
#
# Review #14: a ticket signed with ticket.key proves nothing the agent
# couldn't do itself (HMAC is symmetric). A passkey signature can't be made
# without the owner's device. Part 1 lets the owner enroll passkeys on the
# dashboard and approve with one; the ticket then carries the passkey's
# signature over its exact fields, and the gate records (warn mode) whether
# each matched ticket was passkey-signed. Nothing blocks on it yet.
#
# Trust chain: the first passkey is trusted on first use. Every later one
# must be endorsed by an already trusted passkey (an assertion over the new
# key), so adding a key needs the owner's device. The registry can still be
# rewritten wholesale by anything that writes it; Stage 2 part 2 makes the
# registry and the passkey list protected paths.

PASSKEY_CHALLENGE_MINUTES = 5
PASSKEY_LABEL_MAX = 60


class PasskeyError(ValueError):
    """A passkey step that can't go ahead. ``str(e)`` is plain words."""


def _wa():
    try:
        from . import webauthn as w
    except ImportError:
        import webauthn as w
    return w


def _canon(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _passkey_user_id() -> str:
    return _wa().b64url_encode(hashlib.sha256(b"ceo-pack-owner").digest()[:16])


def _issue_challenge(conn, purpose: str, fields: dict, origin: str) -> tuple:
    """Store a one-time challenge; returns (challenge_id, payload, challenge_b64)."""
    w = _wa()
    now = datetime.now(timezone.utc)
    payload = dict(fields)
    payload.update({
        "v": 1, "purpose": purpose, "origin": w.normalize_origin(origin),
        "nonce": w.b64url_encode(os.urandom(16)), "issued_at": now.isoformat(),
    })
    challenge_id = str(uuid.uuid4())
    expires = (now + timedelta(minutes=PASSKEY_CHALLENGE_MINUTES)).isoformat()
    conn.execute(
        "INSERT INTO passkey_challenges (challenge_id, purpose, payload, created_at, expires_at) "
        "VALUES (?, ?, ?, ?, ?)", (challenge_id, purpose, _canon(payload), now.isoformat(), expires))
    # Old challenges are useless; keep the table small.
    conn.execute("DELETE FROM passkey_challenges WHERE expires_at < ?",
                 ((now - timedelta(days=1)).isoformat(),))
    return challenge_id, payload, w.b64url_encode(w.challenge_for(payload))


def _take_challenge(conn, challenge_id: Any, purpose: str) -> dict:
    """Spend a challenge once. Raises PasskeyError when missing, used or expired."""
    if not isinstance(challenge_id, str) or not challenge_id:
        raise PasskeyError("The passkey request is missing. Start again.")
    row = conn.execute("SELECT * FROM passkey_challenges WHERE challenge_id = ? AND purpose = ?",
                       (challenge_id, purpose)).fetchone()
    if row is None:
        raise PasskeyError("That passkey request wasn't found. Start again.")
    now = datetime.now(timezone.utc).isoformat()
    if row["used_at"]:
        raise PasskeyError("That passkey request was already used. Start again.")
    if row["expires_at"] <= now:
        raise PasskeyError("That passkey request timed out. Start again.")
    cur = conn.execute("UPDATE passkey_challenges SET used_at = ? WHERE challenge_id = ? AND used_at IS NULL",
                       (now, challenge_id))
    if cur.rowcount != 1:
        raise PasskeyError("That passkey request was already used. Start again.")
    return json.loads(row["payload"])


def _endorsement_ok(row: dict, endorser: dict) -> bool:
    """True when ``row``'s endorsement is a valid assertion by ``endorser``
    over exactly this key."""
    w = _wa()
    try:
        e = json.loads(row.get("endorsement") or "")
        pl, resp = e["payload"], e["response"]
        if pl.get("purpose") != "endorse":
            return False
        for k_pl, k_row in (("credential_id", "credential_id"), ("x", "public_x"),
                            ("y", "public_y"), ("rp_id", "rp_id")):
            if pl.get(k_pl) != row.get(k_row):
                return False
        if resp.get("id") != endorser["credential_id"] or endorser["rp_id"] != row["rp_id"]:
            return False
        if w.origin_rp_id(pl.get("origin")) != endorser["rp_id"]:
            return False
        w.verify_assertion(resp, w.challenge_for(pl), pl["origin"], endorser["public_x"], endorser["public_y"])
        return True
    except Exception:
        return False


def _trusted_passkeys_conn(conn) -> dict:
    """{credential_id: row} of every passkey on the trust chain, removed ones
    included (a removed key's past endorsements still stand)."""
    rows = [dict(r) for r in conn.execute(
        "SELECT * FROM passkeys ORDER BY created_at, rowid").fetchall()]
    trusted = {}
    for i, row in enumerate(rows):
        if row.get("endorsed_by") is None:
            if i == 0:
                trusted[row["credential_id"]] = row   # the first passkey: trusted on first use
            continue
        endorser = trusted.get(row["endorsed_by"])
        if endorser is not None and _endorsement_ok(row, endorser):
            trusted[row["credential_id"]] = row
    return trusted


def active_passkeys(db_path: Optional[str] = None, conn=None) -> list:
    """Trusted, not-removed passkeys (rows), oldest first. Never raises."""
    try:
        if conn is not None:
            trusted = _trusted_passkeys_conn(conn)
        else:
            with _connect(db_path) as c:
                trusted = _trusted_passkeys_conn(c)
    except Exception:
        logger.exception("CEO Pack: passkey list unreadable")
        return []
    return [r for r in trusted.values() if r.get("status") == "active"]


def passkey_summary(db_path: Optional[str] = None) -> dict:
    """What the dashboard shows: the owner's passkeys (no key material) and
    any passkey rows that are NOT on the trust chain (shown as a warning)."""
    with _connect(db_path) as conn:
        trusted = _trusted_passkeys_conn(conn)
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM passkeys ORDER BY created_at, rowid").fetchall()]
    keys, untrusted = [], 0
    for r in rows:
        if r["status"] != "active":
            continue
        if r["credential_id"] not in trusted:
            untrusted += 1
            continue
        keys.append({"id": r["credential_id"], "label": r.get("label") or "Passkey",
                     "site": r["rp_id"], "created_at": r["created_at"],
                     "last_used_at": r.get("last_used_at")})
    return {"passkeys": keys, "count": len(keys), "untrusted_count": untrusted}


def _clean_label(label: Any) -> str:
    if not isinstance(label, str):
        return "Passkey"
    text = " ".join(label.split())[:PASSKEY_LABEL_MAX]
    return text or "Passkey"


def _assertion_options(challenge_b64: str, rp_id: str, keys: list) -> dict:
    return {"challenge": challenge_b64, "rpId": rp_id, "timeout": 120000,
            "userVerification": "required",
            "allowCredentials": [{"type": "public-key", "id": k["credential_id"]} for k in keys]}


def _keys_for(conn, rp_id: str) -> list:
    return [k for k in active_passkeys(conn=conn) if k["rp_id"] == rp_id]


def begin_passkey_registration(origin: str, label: Any = None, db_path: Optional[str] = None) -> dict:
    """WebAuthn creation options for a new owner passkey on this origin."""
    w = _wa()
    try:
        rp_id = w.origin_rp_id(origin)
    except w.WebAuthnError as e:
        raise PasskeyError(str(e))
    with _connect(db_path, immediate=True) as conn:
        existing = active_passkeys(conn=conn)
        cid, _pl, ch = _issue_challenge(conn, "register", {"rp_id": rp_id, "label": _clean_label(label)}, origin)
    return {
        "challenge_id": cid,
        "needs_endorsement": bool(existing),
        "options": {
            "challenge": ch, "timeout": 120000, "attestation": "none",
            "rp": {"id": rp_id, "name": "myCEO Pack"},
            "user": {"id": _passkey_user_id(), "name": "owner", "displayName": "myCEO Pack owner"},
            "pubKeyCredParams": [{"type": "public-key", "alg": -7}],
            "authenticatorSelection": {"userVerification": "required", "residentKey": "preferred"},
            "excludeCredentials": [{"type": "public-key", "id": k["credential_id"]}
                                   for k in existing if k["rp_id"] == rp_id],
        },
    }


def _insert_passkey(conn, new: dict, label: str, endorsed_by=None, endorsement=None) -> dict:
    now = datetime.now(timezone.utc).isoformat()
    if conn.execute("SELECT 1 FROM passkeys WHERE credential_id = ?", (new["credential_id"],)).fetchone():
        raise PasskeyError("That passkey is already set up.")
    conn.execute(
        "INSERT INTO passkeys (credential_id, public_x, public_y, rp_id, origin, label, created_at, "
        "sign_count, status, endorsed_by, endorsement) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)",
        (new["credential_id"], new["x"], new["y"], new["rp_id"], new["origin"], label, now,
         int(new.get("sign_count") or 0), endorsed_by, endorsement))
    return {"id": new["credential_id"], "label": label, "site": new["rp_id"], "created_at": now}


def finish_passkey_registration(challenge_id: Any, response: Any, db_path: Optional[str] = None) -> dict:
    """Check the browser's new passkey. The first passkey is enrolled at
    once ({"status": "enrolled"}). Later ones need an existing passkey to
    endorse them: returns {"status": "needs_endorsement", challenge_id,
    options} for ``endorse_passkey_registration``."""
    w = _wa()
    with _connect(db_path, immediate=True) as conn:
        pl = _take_challenge(conn, challenge_id, "register")
        try:
            new = w.verify_registration(response, w.challenge_for(pl), pl["origin"])
        except w.WebAuthnError as e:
            raise PasskeyError("The passkey couldn't be set up: %s." % e)
        if new["rp_id"] != pl["rp_id"]:
            raise PasskeyError("The passkey belongs to a different site.")
        existing = active_passkeys(conn=conn)
        label = _clean_label(pl.get("label"))
        if not conn.execute("SELECT 1 FROM passkeys LIMIT 1").fetchone():
            return {"status": "enrolled", "passkey": _insert_passkey(conn, new, label)}
        endorsers = [k for k in existing if k["rp_id"] == new["rp_id"]]
        if not endorsers:
            raise PasskeyError(
                "Your existing passkeys were made on a different address (%s). Open the dashboard "
                "there to add this one." % ", ".join(sorted({k["rp_id"] for k in existing}) or ["none"]))
        cid, _p, ch = _issue_challenge(conn, "endorse", {
            "credential_id": new["credential_id"], "x": new["x"], "y": new["y"],
            "rp_id": new["rp_id"], "label": label, "sign_count": new["sign_count"],
        }, pl["origin"])
    return {"status": "needs_endorsement", "challenge_id": cid,
            "options": _assertion_options(ch, new["rp_id"], endorsers)}


def endorse_passkey_registration(challenge_id: Any, response: Any, db_path: Optional[str] = None) -> dict:
    """An existing passkey signs off on the new one; then it is enrolled."""
    w = _wa()
    with _connect(db_path, immediate=True) as conn:
        pl = _take_challenge(conn, challenge_id, "endorse")
        endorser = _check_assertion_conn(conn, pl, response)
        new = {"credential_id": pl["credential_id"], "x": pl["x"], "y": pl["y"], "rp_id": pl["rp_id"],
               "origin": pl["origin"], "sign_count": pl.get("sign_count")}
        endorsement = _canon({"payload": pl, "response": _clean_response(response)})
        return {"status": "enrolled", "passkey": _insert_passkey(
            conn, new, _clean_label(pl.get("label")), endorser["credential_id"], endorsement)}


def _clean_response(response: dict) -> dict:
    return {k: response.get(k) for k in ("id", "client_data_json", "authenticator_data", "signature")}


def _check_assertion_conn(conn, pl: dict, response: Any) -> dict:
    """Verify an assertion over ``pl`` by a trusted, active passkey on the
    payload's site. Updates the key's last use. Returns the key row."""
    w = _wa()
    if not isinstance(response, dict):
        raise PasskeyError("The passkey answer is missing.")
    try:
        rp_id = w.origin_rp_id(pl.get("origin"))
    except w.WebAuthnError as e:
        raise PasskeyError(str(e))
    key = next((k for k in _keys_for(conn, rp_id) if k["credential_id"] == response.get("id")), None)
    if key is None:
        raise PasskeyError("That passkey isn't one of your approval passkeys.")
    try:
        got = w.verify_assertion(response, w.challenge_for(pl), pl["origin"], key["public_x"], key["public_y"])
    except w.WebAuthnError as e:
        raise PasskeyError("The passkey didn't check out: %s." % e)
    conn.execute("UPDATE passkeys SET last_used_at = ?, sign_count = MAX(sign_count, ?) WHERE credential_id = ?",
                 (datetime.now(timezone.utc).isoformat(), got["sign_count"], key["credential_id"]))
    return key


def begin_passkey_removal(credential_id: Any, origin: str, db_path: Optional[str] = None) -> dict:
    """Removing a passkey takes a passkey (that one or another)."""
    w = _wa()
    try:
        rp_id = w.origin_rp_id(origin)
    except w.WebAuthnError as e:
        raise PasskeyError(str(e))
    with _connect(db_path, immediate=True) as conn:
        keys = _keys_for(conn, rp_id)
        active = active_passkeys(conn=conn)
        if not any(k["credential_id"] == credential_id for k in active):
            raise PasskeyError("That passkey wasn't found.")
        if len(active) < 2:
            raise PasskeyError("That's your only passkey. Add another one first, so you can still approve.")
        if not keys:
            raise PasskeyError("Open the dashboard on the address your passkeys were made on.")
        cid, _p, ch = _issue_challenge(conn, "remove", {"credential_id": credential_id}, origin)
    return {"challenge_id": cid, "options": _assertion_options(ch, rp_id, keys)}


def finish_passkey_removal(challenge_id: Any, response: Any, db_path: Optional[str] = None) -> dict:
    with _connect(db_path, immediate=True) as conn:
        pl = _take_challenge(conn, challenge_id, "remove")
        _check_assertion_conn(conn, pl, response)
        if len(active_passkeys(conn=conn)) < 2:
            raise PasskeyError("That's your only passkey. Add another one first, so you can still approve.")
        removal = _canon({"payload": pl, "response": _clean_response(response)})
        cur = conn.execute(
            "UPDATE passkeys SET status = 'removed', removed_at = ?, removal = ? "
            "WHERE credential_id = ? AND status = 'active'",
            (datetime.now(timezone.utc).isoformat(), removal, pl["credential_id"]))
        if cur.rowcount != 1:
            raise PasskeyError("That passkey was already removed.")
    return {"status": "removed", "id": pl["credential_id"]}


def preview_hash(preview: Optional[str]) -> str:
    """Fingerprint of the redacted action text the owner reads."""
    return hashlib.sha256((preview or "").encode("utf-8", "replace")).hexdigest()


def begin_passkey_approval(task_id: str, origin: str, shown: Optional[str] = None,
                           db_path: Optional[str] = None) -> dict:
    """WebAuthn request options for approving one task's recorded action.
    The passkey signs the task, the tool, the arguments hash, a nonce and
    the ticket's expiry — the exact ticket that approval will mint — and
    the fingerprint of the action text the owner reads. In block mode the
    gate compares that text with the real call, so a registry edit can't
    show one action and approve another. ``shown``: the text the page had
    on screen; refused when the task has another one by now."""
    w = _wa()
    try:
        rp_id = w.origin_rp_id(origin)
    except w.WebAuthnError as e:
        raise PasskeyError(str(e))
    with _connect(db_path, immediate=True) as conn:
        task = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if task is None:
            raise PasskeyError("Task not found.")
        if task["status"] != "proposed" or not task["approval_required"]:
            raise PasskeyError("This task isn't waiting for your approval.")
        if not (task["action_tool"] and task["action_args_hash"]):
            raise PasskeyError("This task has no recorded action to sign.")
        if shown is not None and shown != task["action_preview"]:
            raise PasskeyError("This action changed since the page loaded. Reload the page and read it again.")
        keys = _keys_for(conn, rp_id)
        if not keys:
            raise PasskeyError("No approval passkey is set up for this address yet.")
        ttl = BLOCK_TTL_MINUTES if _gate_settings_conn(conn)["mode"] == "block" else TOKEN_TTL_MINUTES
        expires = (datetime.now(timezone.utc) + timedelta(minutes=ttl)).isoformat()
        cid, _p, ch = _issue_challenge(conn, "approve", {
            "task_id": task_id, "tool_name": task["action_tool"],
            "args_hash": task["action_args_hash"], "expires_at": expires,
            "preview_sha256": preview_hash(task["action_preview"]),
        }, origin)
    return {"challenge_id": cid, "options": _assertion_options(ch, rp_id, keys)}


def take_passkey_approval(challenge_id: Any, task_id: str, response: Any,
                          db_path: Optional[str] = None) -> dict:
    """Check the owner's passkey answer for an approval and spend its
    challenge. Returns {credential_id, payload, response} for approve_task.
    Raises PasskeyError."""
    with _connect(db_path, immediate=True) as conn:
        pl = _take_challenge(conn, challenge_id, "approve")
        if pl.get("task_id") != task_id:
            raise PasskeyError("That passkey request was for a different task.")
        key = _check_assertion_conn(conn, pl, response)
    return {"credential_id": key["credential_id"], "payload": pl, "response": _clean_response(response)}


def ticket_passkey_state(row: dict, db_path: Optional[str] = None, keys: Optional[list] = None) -> str:
    """``ok`` when the ticket carries a valid owner passkey signature over
    its own task, tool, arguments hash and expiry; ``none`` when it carries
    none; ``invalid`` otherwise. Never raises."""
    if not isinstance(row, dict) or not row.get("passkey_cred"):
        return "none"
    w = _wa()
    try:
        pl = json.loads(row.get("passkey_payload") or "")
        resp = json.loads(row.get("passkey_proof") or "")
        if pl.get("purpose") != "approve":
            return "invalid"
        for f in ("task_id", "tool_name", "args_hash", "expires_at"):
            if pl.get(f) != row.get(f):
                return "invalid"
        if resp.get("id") != row["passkey_cred"]:
            return "invalid"
        if keys is None:
            keys = active_passkeys(db_path)
        key = next((k for k in keys if k["credential_id"] == row["passkey_cred"]), None)
        if key is None or w.origin_rp_id(pl.get("origin")) != key["rp_id"]:
            return "invalid"
        w.verify_assertion(resp, w.challenge_for(pl), pl["origin"], key["public_x"], key["public_y"])
        return "ok"
    except Exception:
        return "invalid"


# ---------- Passkey-signed gate settings (Stage 2, part 2) ----------
#
# Config files can be edited by the agent, so the two settings that could
# switch the gate off count only when an owner passkey signed them:
#
# - ``mode``: "block" or "warn". The last signed record wins over config.
# - ``allow``: shell / file-write tools (gate_paths.voids_gate) that may run
#   without a ticket. Listing one in gate_allow_tools isn't enough.
#
# The dashboard's Approvals tab signs both. ``mode`` is what makes the gate
# block (part 3, gate.py).

GATE_MODES = ("warn", "block")
GATE_SETTING_KINDS = ("mode", "allow")
GATE_ALLOW_MAX = 50
_GATE_TOOL_RE = re.compile(r"[A-Za-z0-9_.:\-]{1,128}")


def _gate_setting_value(kind: Any, value: Any):
    if kind == "mode":
        if value not in GATE_MODES:
            raise PasskeyError("The safety check is either warn or block.")
        return value
    if kind == "allow":
        if not isinstance(value, (list, tuple)) or len(value) > GATE_ALLOW_MAX \
                or not all(isinstance(v, str) and _GATE_TOOL_RE.fullmatch(v) for v in value):
            raise PasskeyError("That isn't a list of tool names.")
        return sorted(set(value))
    raise PasskeyError("That setting can't be signed.")


def _signed_before_removal(pl: dict, key: dict) -> bool:
    if key.get("status") == "active":
        return True
    # A record signed before its passkey was removed still stands; otherwise
    # removing a passkey could quietly switch block mode off.
    try:
        return datetime.fromisoformat(pl["issued_at"]) < datetime.fromisoformat(key["removed_at"])
    except (KeyError, TypeError, ValueError):
        return False


def _gate_setting_ok(row: dict, trusted: dict) -> Optional[dict]:
    """The signed payload of a gate_settings row, or None when it isn't a
    valid passkey signature over exactly this row."""
    w = _wa()
    try:
        pl, resp = json.loads(row["payload"]), json.loads(row["proof"])
        key = trusted.get(row["credential_id"])
        if key is None or resp.get("id") != row["credential_id"] or not _signed_before_removal(pl, key):
            return None
        if pl.get("purpose") != "gate_setting" or pl.get("kind") != row["kind"] or pl.get("seq") != row["seq"]:
            return None
        if _gate_setting_value(pl["kind"], pl["value"]) != pl["value"]:
            return None
        if w.origin_rp_id(pl.get("origin")) != key["rp_id"]:
            return None
        w.verify_assertion(resp, w.challenge_for(pl), pl["origin"], key["public_x"], key["public_y"])
        return pl
    except Exception:
        return None


_GATE_SETTINGS_MAX = 500          # far past real use; more means someone is flooding the table
_GATE_SETTINGS_CACHE: dict = {}   # one entry: exact rows -> verified answer


def _gate_settings_conn(conn) -> dict:
    rows = [dict(r) for r in conn.execute(
        "SELECT * FROM gate_settings ORDER BY seq DESC LIMIT ?", (_GATE_SETTINGS_MAX + 1,)).fetchall()]
    if len(rows) > _GATE_SETTINGS_MAX:
        raise sqlite3.DatabaseError("too many gate_settings rows")
    # The answer depends only on these rows, and the gate asks on every tool
    # call: re-check the signatures only when a row changed.
    keys = [tuple(r) for r in conn.execute("SELECT * FROM passkeys ORDER BY created_at, rowid").fetchall()]
    ident = hashlib.sha256(repr((keys, [tuple(r.values()) for r in rows])).encode("utf-8", "replace")).hexdigest()
    hit = _GATE_SETTINGS_CACHE.get(ident)
    if hit is None:
        hit = _verify_gate_settings(rows, _trusted_passkeys_conn(conn))
        _GATE_SETTINGS_CACHE.clear()
        _GATE_SETTINGS_CACHE[ident] = hit
    return dict(hit, allow=list(hit["allow"]))


def _verify_gate_settings(rows: list, trusted: dict) -> dict:
    out = {"mode": None, "mode_seq": 0, "mode_origin": None, "allow": [], "allow_seq": 0, "invalid": 0,
           "root": next(iter(trusted), None)}
    for row in rows:
        if row["kind"] in GATE_SETTING_KINDS and out[row["kind"] + "_seq"]:
            continue   # a newer valid record already decided this one
        pl = _gate_setting_ok(row, trusted)
        if pl is None:
            out["invalid"] += 1
            continue
        out[pl["kind"]] = pl["value"]
        out[pl["kind"] + "_seq"] = pl["seq"]
        if pl["kind"] == "mode":
            out["mode_origin"] = pl["origin"]   # where the owner's passkey works
    return out


def signed_gate_settings(db_path: Optional[str] = None, timeout: float = 1.0) -> dict:
    """The settings the owner signed: {"mode": None | "warn" | "block",
    "mode_seq", "mode_origin": the dashboard address it was signed on, "allow": [tool names], "allow_seq", "invalid": rows that
    don't check out, "root": the first passkey's id}. Raises
    FileNotFoundError / sqlite3.Error when the registry can't be read, so
    the gate can tell "never signed" from "can't tell"."""
    with _read_connect(db_path, timeout=timeout) as conn:
        return _gate_settings_conn(conn)


def _may_sign_allow(tool: str) -> bool:
    """What the allow list can hold: a low-risk action, or a shell / file
    tool the owner also listed in the config (it has its own warning)."""
    try:
        from .action_kinds import low_risk
        from .gate_paths import voids_gate
    except ImportError:
        from action_kinds import low_risk
        from gate_paths import voids_gate
    return low_risk(tool) or voids_gate(tool)


def begin_gate_setting(kind: str, value: Any, origin: str, db_path: Optional[str] = None) -> dict:
    """WebAuthn request options for signing one gate setting."""
    w = _wa()
    value = _gate_setting_value(kind, value)
    if kind == "allow":
        always = [v for v in value if not _may_sign_allow(v)]
        if always:
            raise PasskeyError("%s always asks. Only low-risk actions can run without your OK." % ", ".join(always))
    try:
        rp_id = w.origin_rp_id(origin)
    except w.WebAuthnError as e:
        raise PasskeyError(str(e))
    with _connect(db_path, immediate=True) as conn:
        keys = _keys_for(conn, rp_id)
        if not keys:
            raise PasskeyError("Set up a passkey on this address first.")
        cur = _gate_settings_conn(conn)
        seq = max(cur["mode_seq"], cur["allow_seq"]) + 1
        cid, _p, ch = _issue_challenge(conn, "gate_setting", {"kind": kind, "value": value, "seq": seq}, origin)
    return {"challenge_id": cid, "options": _assertion_options(ch, rp_id, keys)}


def finish_gate_setting(challenge_id: Any, response: Any, kind: str, db_path: Optional[str] = None) -> dict:
    """Check the owner's passkey and record the setting."""
    with _connect(db_path, immediate=True) as conn:
        pl = _take_challenge(conn, challenge_id, "gate_setting")
        if pl.get("kind") != kind:
            raise PasskeyError("That passkey request was for a different setting. Start again.")
        cur = _gate_settings_conn(conn)
        if pl["seq"] != max(cur["mode_seq"], cur["allow_seq"]) + 1:
            raise PasskeyError("The safety settings changed meanwhile. Start again.")
        key = _check_assertion_conn(conn, pl, response)
        # Any row already at this seq failed its signature check above.
        conn.execute(
            "INSERT OR REPLACE INTO gate_settings (seq, kind, payload, credential_id, proof, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (pl["seq"], kind, _canon(pl), key["credential_id"], _canon(_clean_response(response)),
             datetime.now(timezone.utc).isoformat()))
        shown = pl["value"] if kind == "mode" else (", ".join(pl["value"]) or "none")
        _log_gate_decision_conn(conn, decision="gate_setting", actor="owner (dashboard, passkey)",
                                reason=("%s: %s" % (kind, shown))[:200], passkey="ok")
    return {"status": "saved", "kind": kind, "value": pl["value"], "seq": pl["seq"]}
