"""Postgres adapter that looks like the sqlite3 subset tasks.py uses.

Active only when CEO_PACK_DATABASE_URL is set (the hosted MCP server).
Without it, the registry stays on local SQLite exactly as before.
psycopg is imported lazily so the Hermes plugin keeps zero extra deps.
"""

import contextvars
import os

# The signed-in CEO Pack account for this request (hosted server). Set by
# mcp_server after the OAuth token is verified. Every Postgres transaction
# carries it as ceo_pack.user_id; row-level security scopes every board
# table to that owner. Unset => tables read as empty and inserts fail.
CURRENT_USER = contextvars.ContextVar("ceo_pack_user", default=None)

SCHEMA = os.environ.get("CEO_PACK_PG_SCHEMA", "ceo_pack")


def database_url():
    return (os.environ.get("CEO_PACK_DATABASE_URL") or "").strip() or None


class Row(tuple):
    """Tuple that also answers row["col"], row.keys() and dict(row)."""

    def __new__(cls, cols, values):
        self = super().__new__(cls, values)
        self._cols = tuple(cols)
        return self

    def __getitem__(self, key):
        if isinstance(key, str):
            try:
                return tuple.__getitem__(self, self._cols.index(key))
            except ValueError:
                raise IndexError("No item with that key: %r" % key)
        return tuple.__getitem__(self, key)

    def keys(self):
        return list(self._cols)


def _row_factory(cursor):
    cols = [d.name for d in cursor.description] if cursor.description else []
    return lambda values: Row(cols, values)


def _translate(sql):
    # sqlite "?" placeholders -> psycopg "%s"; escape literal "%".
    return sql.replace("%", "%%").replace("?", "%s")


class Conn:
    def __init__(self, raw):
        self._raw = raw
        self.total_changes = 0  # like sqlite3: rows changed by writes on this connection

    def execute(self, sql, params=()):
        # sqlite stores True/False as 1/0; the Postgres columns are integer.
        args = tuple(int(p) if isinstance(p, bool) else p for p in params) if params else None
        cur = self._raw.execute(_translate(sql), args)
        if sql.lstrip()[:6].upper() in ("INSERT", "UPDATE", "DELETE") and cur.rowcount > 0:
            self.total_changes += cur.rowcount
        return cur

    def commit(self):
        self._raw.commit()

    def rollback(self):
        self._raw.rollback()

    def close(self):
        self._raw.close()


_GOOD_URL = None  # first candidate that connected, reused for the life of the instance


def _candidates(url=None):
    # CEO_PACK_DATABASE_URL may hold several URLs separated by whitespace or "|"
    # (e.g. two pooler hosts); the first one that connects wins.
    raw = url or database_url() or ""
    return [u for u in raw.replace("|", " ").split() if u]


def connect(url=None):
    import psycopg  # lazy: only the hosted server needs it

    global _GOOD_URL
    order = _candidates(url)
    if _GOOD_URL in order:
        order = [_GOOD_URL] + [u for u in order if u != _GOOD_URL]
    last = None
    for u in order:
        try:
            raw = psycopg.connect(
                u,
                autocommit=False,
                row_factory=_row_factory,
                prepare_threshold=None,  # Supabase pooler (transaction mode): no prepared statements
                options="-c search_path=%s" % SCHEMA,
                connect_timeout=8,
            )
        except Exception as e:  # try the next candidate
            last = e
            continue
        _GOOD_URL = u
        uid = CURRENT_USER.get()
        if uid:
            # transaction-local (is_local=true): safe behind a transaction pooler
            raw.execute("select set_config('ceo_pack.user_id', %s, true)", (str(uid),))
        return Conn(raw)
    raise last or RuntimeError("no database URL configured")


def health():
    """Backend status without secrets: which pooler host (if any) answered."""
    if not database_url():
        return {"backend": "sqlite-tmp", "persistent": False}
    try:
        c = connect()
        try:
            n = c.execute("SELECT count(*) FROM tasks").fetchone()[0]
        finally:
            c.close()
        host = (_GOOD_URL or "").split("@")[-1].split("/")[0]
        return {"backend": "postgres", "persistent": True, "host": host, "tasks": n}
    except Exception as e:
        return {"backend": "postgres", "persistent": False, "error": type(e).__name__ + ": " + str(e).split("\n")[0][:200]}


def integrity_errors():
    try:
        import psycopg
        return (psycopg.errors.IntegrityError,)
    except Exception:
        return ()
