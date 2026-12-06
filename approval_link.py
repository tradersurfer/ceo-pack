"""One-time approval links for Type 1 tasks (hosted MCP server).

A link is single-use, expires after LINK_TTL_MINUTES, and is bound to one
task (and so to that task's recorded exact action). Only a SHA-256 of the
secret is stored. Opening the link (GET) shows the task and changes nothing;
only the explicit POST approves.

HONEST LIMIT: the link is handed back in the chat, so the model can see it.
This is a convention-only gate ("the model must not open it"), not owner
verification. Approvals made this way are recorded minted_via="chat_link".
"""

import hashlib
import os
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

try:
    from . import tasks
except ImportError:  # running with the folder on sys.path
    import tasks

LINK_TTL_MINUTES = 10
MINTED_VIA = "chat_link"


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def public_base_url() -> Optional[str]:
    explicit = (os.environ.get("CEO_PACK_PUBLIC_URL") or "").strip().rstrip("/")
    if explicit:
        return explicit
    host = (os.environ.get("VERCEL_PROJECT_PRODUCTION_URL") or os.environ.get("VERCEL_URL") or "").strip()
    return ("https://" + host) if host else None


def create_link(task_id: str, db_path: Optional[str] = None) -> Optional[dict]:
    """Mint a fresh link for a task that is still awaiting approval."""
    task = tasks.get_task(task_id, db_path=db_path)
    if not task or task.get("status") != "proposed" or not task.get("approval_required"):
        return None
    secret = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    expires = (now + timedelta(minutes=LINK_TTL_MINUTES)).isoformat()
    with tasks._connect(db_path) as conn:
        conn.execute(
            "INSERT INTO approval_links (link_hash, task_id, created_at, expires_at, status) VALUES (?, ?, ?, ?, 'live')",
            (_hash(secret), task_id, now.isoformat(), expires),
        )
    base = public_base_url()
    path = "/approve/" + secret
    return {
        "approval_url": (base + path) if base else None,
        "approval_path": path,
        "expires_at": expires,
        "expires_in_minutes": LINK_TTL_MINUTES,
    }


def preview(secret: str, db_path: Optional[str] = None) -> Optional[dict]:
    """What the link would approve, or None when it is unknown/used/expired.
    Read-only."""
    now = datetime.now(timezone.utc).isoformat()
    with tasks._connect(db_path) as conn:
        row = conn.execute(
            "SELECT task_id FROM approval_links WHERE link_hash = ? AND status = 'live' AND used_at IS NULL AND expires_at > ?",
            (_hash(secret), now),
        ).fetchone()
    if not row:
        return None
    task = tasks.get_task(row["task_id"], db_path=db_path)
    if not task or task.get("status") != "proposed":
        return None
    return task


def approve(secret: str, approved_by: str = "owner (approval link)", db_path: Optional[str] = None) -> tuple:
    """Spend the link and approve its task. Returns (outcome, task_id).

    Outcomes: approved | invalid (unknown, used or expired) | not_pending
    (link was valid but the task is no longer awaiting approval). The link is
    burnt first, atomically, so a second POST can never approve again."""
    now = datetime.now(timezone.utc).isoformat()
    with tasks._connect(db_path) as conn:
        row = conn.execute(
            "SELECT task_id FROM approval_links WHERE link_hash = ? AND status = 'live' AND used_at IS NULL AND expires_at > ?",
            (_hash(secret), now),
        ).fetchone()
        if not row:
            return "invalid", None
        task_id = row["task_id"]
        conn.execute(
            "UPDATE approval_links SET status = 'used', used_at = ? WHERE link_hash = ? AND status = 'live' AND used_at IS NULL",
            (now, _hash(secret)),
        )
        if conn.total_changes < 1:
            return "invalid", None  # lost a race with another POST
    ok = tasks.approve_task(
        task_id, approved_by,
        note="Approved via one-time link (the link was visible in chat; convention-only gate)",
        minted_via=MINTED_VIA, db_path=db_path,
    )
    return ("approved" if ok else "not_pending"), task_id
