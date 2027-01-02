"""Seat profiles (v0.6.x): every C-suite seat gets its own Hermes agent.

Before this, only the head seat could be bound to a Hermes profile
(``head_profile``); every other seat was the main agent wearing a name tag,
so chatting with "Money" got the main agent answering as itself.

This module links a seat to the owner's existing Hermes profile, or creates
one through Hermes' own ``hermes_cli.profile_provision.provision_profile``
(the same path as ``hermes profile create``) when the owner explicitly picks
"create". A created profile gets its own SOUL.md with the seat's lane and no
PATH alias. It copies nothing by default: no API keys, no model, never OAuth
logins. The owner may opt in to sharing API keys (never logins) when creating
one; see :func:`provision`.

Bindings live in ``ceo_pack_seat_profiles.json`` next to the task DB, so the
agent process and the dashboard process see the same bindings without
sharing memory (same pattern as the roster snapshot). The file holds profile
names only, never keys.
"""
import json
import logging
import re
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

FILE_NAME = "ceo_pack_seat_profiles.json"
FILE_VERSION = 1

# Default profile name per seat. Plain, lowercase, valid Hermes profile names.
DEFAULT_NAMES = {
    "CEO": "ceo",
    "CFO": "cfo",
    "COO": "coo",
    "CTO": "cto",
    "CMO": "cmo",
    "CLO": "clo",
    "Chief of Staff": "chief-of-staff",
    "CRO": "cro",
}

_TITLES = {
    "CEO": "Chief Executive Officer",
    "CFO": "Chief Financial Officer",
    "COO": "Chief Operating Officer",
    "CTO": "Chief Technology Officer",
    "CMO": "Chief Marketing Officer",
    "CLO": "Chief Legal Officer",
    "Chief of Staff": "Chief of Staff",
    "CRO": "Chief Revenue Officer",
}

_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")

# How an existing profile is recognised as a seat's agent, by its
# description: the seat's abbreviation as a word, or its title.
_SEAT_WORDS = {
    "CEO": [r"\bCEO\b", r"chief executive"],
    "CFO": [r"\bCFO\b", r"chief financial"],
    "COO": [r"\bCOO\b", r"chief operating"],
    "CTO": [r"\bCTO\b", r"chief technology", r"chief technical"],
    "CMO": [r"\bCMO\b", r"chief marketing"],
    "CLO": [r"\bCLO\b", r"chief legal", r"general counsel"],
    "Chief of Staff": [r"\bCoS\b", r"chief of staff"],
    "CRO": [r"\bCRO\b", r"chief revenue"],
}

# CEO Pack's model: Hermes itself is the COO. With no COO profile of its
# own, the COO seat is the main agent (the default profile), not a new one.
MAIN_AGENT_SEAT = "COO"
MAIN_AGENT_PROFILE = "default"


def _tasks():
    try:
        from . import tasks
    except ImportError:
        import tasks
    return tasks


def _orch():
    try:
        from . import orchestration
    except ImportError:
        import orchestration
    return orchestration


def bindings_path(db_path: Optional[str] = None) -> Path:
    return _tasks().roster_snapshot_path(db_path).parent / FILE_NAME


def load(db_path: Optional[str] = None) -> dict:
    """Seat -> profile name. A missing or corrupt file is an empty map."""
    try:
        data = json.loads(bindings_path(db_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    raw = data.get("bindings") if isinstance(data, dict) else None
    if not isinstance(raw, dict):
        return {}
    orch = _orch()
    out = {}
    for seat, name in raw.items():
        canon = orch.normalize_seat(seat) if isinstance(seat, str) else None
        if canon and isinstance(name, str) and _NAME_RE.match(name.strip()):
            out[canon] = name.strip()
    return out


def save(bindings: dict, db_path: Optional[str] = None) -> None:
    _tasks().atomic_write_json(bindings_path(db_path), {"version": FILE_VERSION, "bindings": bindings})


def apply(db_path: Optional[str] = None) -> int:
    """Apply saved bindings to the in-memory roster. Returns how many."""
    orch = _orch()
    n = 0
    for seat, name in load(db_path).items():
        ok, _err = orch.set_seat_binding(seat, profile=name)
        n += 1 if ok else 0
    return n


def bind(seat: str, profile: str, db_path: Optional[str] = None) -> tuple:
    """Bind *seat* to an existing profile name. Returns (ok, error)."""
    orch = _orch()
    canon = orch.normalize_seat(seat) if isinstance(seat, str) else None
    if canon is None:
        return False, "Unknown seat %r. Valid: %s." % (seat, ", ".join(orch.SEATS))
    name = (profile or "").strip()
    if not _NAME_RE.match(name):
        return False, "Profile names are lowercase letters, numbers, dash or underscore."
    try:
        with _tasks().state_lock(bindings_path(db_path)):
            current = load(db_path)
            current[canon] = name
            save(current, db_path)
    except OSError as exc:
        return False, "Could not save the seat map (%s)." % type(exc).__name__
    orch.set_seat_binding(canon, profile=name)
    return True, None


def seat_soul(seat: str, display_name: str = "", business_name: str = "") -> str:
    """SOUL.md for a seat's agent: who it is, its lane, how it works."""
    orch = _orch()
    title = _TITLES.get(seat, seat)
    duties = orch.CAPABILITY_CHECKLISTS.get(seat, [])
    who = display_name.strip() if display_name and display_name.strip() else seat
    biz = (" for %s" % business_name.strip()) if business_name and business_name.strip() else ""
    lines = [
        "# %s" % who,
        "",
        "You are %s, the %s (%s) seat of this business's AI C-suite%s." % (who, title, seat, biz),
        "You work for the owner. The CEO seat holds priorities; you own your lane and report back.",
        "",
        "## Your lane",
    ]
    lines += ["- %s" % d[:1].upper() + d[1:] for d in duties] if duties else ["- Work the tasks assigned to your seat."]
    lines += [
        "",
        "## How you work",
        "- Answer as %s, in plain words a business owner can act on. Lead with the answer." % who,
        "- Stay in your lane. If a request belongs to another seat, say which seat and why.",
        "- One owner and one due date per task. Say what done looks like before you start.",
        "- Anything that spends money, signs, files, or contacts someone outside the business is a "
        "Type 1 action: stop and ask the owner first.",
        "- Done means verified: say how you checked it, or say it is unchecked.",
    ]
    return "\n".join(lines) + "\n"


def _hermes():
    """Hermes' own profile helpers, or None outside a Hermes host."""
    try:
        from hermes_cli import profile_provision, profiles
        return profile_provision, profiles
    except Exception:
        return None


def _existing_profiles():
    """[(name, description, is_default)] from Hermes, or [] outside Hermes."""
    host = _hermes()
    if host is None:
        return []
    try:
        infos = host[1].list_profiles(lazy_skill_count=True)
    except TypeError:
        infos = host[1].list_profiles()
    except Exception:
        return []
    out = []
    for info in infos or []:
        name = getattr(info, "name", None) or (info.get("name") if isinstance(info, dict) else None)
        if not name:
            continue
        desc = getattr(info, "description", None)
        if desc is None and isinstance(info, dict):
            desc = info.get("description")
        dflt = getattr(info, "is_default", None)
        if dflt is None and isinstance(info, dict):
            dflt = info.get("is_default")
        out.append((str(name), str(desc or ""), bool(dflt) or name == MAIN_AGENT_PROFILE))
    return out


def match_existing(seat: str, profiles: list, taken=()) -> Optional[str]:
    """The user's existing profile for *seat*, if one is clearly it.

    Name first (``cfo``, ``cfo-agent``, ``agent-cfo``), then a description
    that names the seat ("CFO Agent — ...", "Sales Bot — Chief Revenue
    Officer"). The main agent and profiles already bound to another seat
    are never matched.
    """
    slug = DEFAULT_NAMES.get(seat)
    if not slug:
        return None
    usable = [(n, d) for n, d, dflt in profiles if not dflt and n not in taken]
    names = {n for n, _d in usable}
    for cand in (slug, slug + "-agent", "agent-" + slug):
        if cand in names:
            return cand
    if seat == "Chief of Staff":
        for n, _d in usable:
            if "chief-of-staff" in n or re.search(r"(^|-)cos(-|$)", n):
                return n
    for n, d in usable:
        if any(re.search(w, d, re.IGNORECASE) for w in _SEAT_WORDS.get(seat, [])):
            return n
    return None


def status(db_path: Optional[str] = None) -> list:
    """Per seat: bound profile, suggested name, and whether it exists."""
    orch = _orch()
    saved = load(db_path)
    host = _hermes()
    existing = _existing_profiles()
    rows = []
    for seat in orch.SEATS:
        match = match_existing(seat, existing, taken=set(saved.values())) if seat not in saved else None
        name = saved.get(seat) or match or DEFAULT_NAMES[seat]
        exists = None
        if host is not None:
            try:
                exists = bool(host[1].profile_exists(name))
            except Exception:
                exists = None
        rows.append({"seat": seat, "profile": saved.get(seat), "suggested": name,
                     "matches_existing": bool(match), "exists": exists, "bound": seat in saved})
    return rows


def link_existing(seat: str, db_path: Optional[str] = None) -> dict:
    """Link *seat* to an agent the owner already has, never creating one.

    Outcomes: ``already_bound``, ``bound_existing`` (a profile that clearly is
    this seat, by name or description), ``bound_main_agent`` (the COO seat and
    the main agent), ``needs_choice`` (nothing matches: the seat stays unbound
    until the owner picks or creates one), or ``error``. Never raises.
    """
    orch = _orch()
    canon = orch.normalize_seat(seat) if isinstance(seat, str) else None
    if canon is None:
        return {"seat": seat, "outcome": "error", "error": "Unknown seat."}
    saved = load(db_path)
    if canon in saved:
        return {"seat": canon, "outcome": "already_bound", "profile": saved[canon]}
    if _hermes() is None:
        return {"seat": canon, "outcome": "error",
                "error": "Hermes' profile tools aren't available here. Run this inside Hermes."}
    existing = _existing_profiles()
    match = match_existing(canon, existing, taken=set(saved.values()))
    if match:
        bind(canon, match, db_path)
        return {"seat": canon, "outcome": "bound_existing", "profile": match}
    if canon == MAIN_AGENT_SEAT and any(dflt for _n, _d, dflt in existing):
        bind(canon, MAIN_AGENT_PROFILE, db_path)
        return {"seat": canon, "outcome": "bound_main_agent", "profile": MAIN_AGENT_PROFILE}
    return {"seat": canon, "outcome": "needs_choice", "suggested": DEFAULT_NAMES[canon]}


def _launch_is_root() -> bool:
    """Is CEO Pack running in the root (default) profile?"""
    try:
        from hermes_constants import get_default_hermes_root, get_hermes_home
        return Path(get_hermes_home()).resolve() == Path(get_default_hermes_root()).resolve()
    except Exception:
        return False


def provision(seat: str, display_name: str = "", business_name: str = "",
              db_path: Optional[str] = None, share_keys: bool = False) -> dict:
    """Create a new Hermes profile for *seat* and bind it. Owner action only:
    call this only after the owner explicitly picked "create".

    By default nothing is copied into the new profile: no API keys, no model,
    no logins. With ``share_keys=True`` (the owner ticked "share my API keys")
    the launch profile's API keys and model are copied through Hermes' own
    ``mirror_credentials``, and logins are never copied: that is only allowed
    from the root profile, where Hermes shares the root's logins by reading
    them in place instead of copying ``auth.json`` (many providers use
    single-use refresh tokens, so a copy would sign the main profile out).

    Outcomes: ``created``, ``already_bound``, or ``error``. Never raises.
    """
    orch = _orch()
    canon = orch.normalize_seat(seat) if isinstance(seat, str) else None
    if canon is None:
        return {"seat": seat, "outcome": "error", "error": "Unknown seat."}
    saved = load(db_path)
    if canon in saved:
        return {"seat": canon, "outcome": "already_bound", "profile": saved[canon]}
    host = _hermes()
    if host is None:
        return {"seat": canon, "outcome": "error",
                "error": "Hermes' profile tools aren't available here. Run this inside Hermes."}
    if share_keys and not _launch_is_root():
        return {"seat": canon, "outcome": "error",
                "error": "Sharing API keys only works from your main Hermes profile. Create the seat "
                         "without sharing, or open myCEO Pack from your main profile."}
    profile_provision, profiles = host
    name = DEFAULT_NAMES[canon]
    try:
        if profiles.profile_exists(name):
            return {"seat": canon, "outcome": "error",
                    "error": "A profile named %r already exists. Link it instead of creating a new one." % name}
        disp = (orch.get_seat_display(canon) or {}).get("display_name") or display_name
        request = profile_provision.ProfileCreateRequest(
            name=name,
            description="myCEO Pack %s seat" % canon,
            soul=seat_soul(canon, disp or "", business_name or orch.INSTALL.get("business_name", "")),
            alias=False,                       # no wrapper script on the user's PATH
            mirror_credentials=bool(share_keys),  # API keys + model only when the owner opted in
            share_auth=True,                   # never copy auth.json (OAuth logins)
        )
        result = profile_provision.provision_profile(request)
    except Exception as exc:  # noqa: BLE001 -- reported to the owner, never raised
        logger.warning("CEO Pack: creating the %s seat profile failed", canon, exc_info=True)
        return {"seat": canon, "outcome": "error", "error": str(exc)[:300] or exc.__class__.__name__}
    bind(canon, name, db_path)
    out = {"seat": canon, "outcome": "created", "profile": name, "shared_keys": bool(share_keys),
           "warnings": list(getattr(result, "warnings", []) or [])[:5]}
    if not share_keys:
        out["next"] = ("It has no API keys or model yet. Give it one in Hermes (Models, or "
                       "`hermes -p %s model`) before you chat with it." % name)
    return out


def link_all(db_path: Optional[str] = None) -> list:
    """Link every seat that clearly matches an existing agent. Creates nothing."""
    return [link_existing(seat, db_path=db_path) for seat in _orch().SEATS]


# --- CEO Pack in each seat profile ----------------------------------------
# Each Hermes profile keeps its own plugins, so a seat's own bot only gets
# CEO Pack (its /ceo commands, tools and approval gate) if CEO Pack is
# installed and enabled in that profile too.
#
# CEO Pack does NOT install itself into other profiles, enable itself there,
# or write any profile's config. Turning on allow_gateway_injection is the
# owner's call. Setup hands the owner Hermes' own commands for each seat,
# ready to paste into a terminal (Hermes' install safety scan runs there,
# with the owner present), and the dashboard checks each seat until it's
# there (:func:`check_installed`, read-only).

PLUGIN_NAME = "ceo-pack"
DEFAULT_SOURCE = "https://github.com/tradersurfer/ceo-pack.git"

# The install source is pasted by the owner into a real terminal, so it
# must be a plain repository URL: no spaces, quotes, $, `, ;, |, &, etc.
# Anything else (e.g. a tampered .git/config) falls back to DEFAULT_SOURCE.
_SAFE_SOURCE_RE = re.compile(
    r"^(?:https://[A-Za-z0-9.-]+(?::\d{1,5})?(?:/[A-Za-z0-9._~-]+)+/?"
    r"|git@[A-Za-z0-9.-]+:[A-Za-z0-9._~-]+(?:/[A-Za-z0-9._~-]+)*)$")
_SAFE_REV_RE = re.compile(r"^(?:[0-9a-f]{40}|v\d+\.\d+\.\d+)$")


def release_tag() -> Optional[str]:
    """``v<version>`` from plugin.yaml: the pin used when there is no .git to
    read a commit from, so seats never install whatever is on main at that
    moment (review #27). None when the manifest can't be read."""
    try:
        text = (Path(__file__).resolve().parent / "plugin.yaml").read_text(encoding="utf-8")
    except OSError:
        return None
    m = re.search(r"^version:\s*([0-9]+\.[0-9]+\.[0-9]+)\s*$", text, re.M)
    return "v" + m.group(1) if m else None


def _git_dir() -> Optional[Path]:
    here = Path(__file__).resolve().parent
    git = here / ".git"
    try:
        if git.is_file():  # worktree / submodule pointer: "gitdir: <path>"
            line = git.read_text(encoding="utf-8").strip()
            if line.startswith("gitdir:"):
                git = (here / line.split(":", 1)[1].strip()).resolve()
    except OSError:
        return None
    return git if git.is_dir() else None


def install_source() -> str:
    """Where this CEO Pack came from: its git remote URL, read from the .git
    files (no subprocess), credentials stripped. Falls back to the public
    repo. Never carries a ``#fragment``: Hermes reads that as a
    subdirectory, not a branch (see :func:`install_revision`)."""
    git = _git_dir()
    if git is not None:
        try:
            cfg = (git / "config").read_text(encoding="utf-8")
            m = re.search(r'\[remote "origin"\][^\[]*?url\s*=\s*(\S+)', cfg, re.S)
            url = m.group(1).strip() if m else ""
            url = re.sub(r"^(https://)[^@/]+@", r"\1", url)
            if _SAFE_SOURCE_RE.fullmatch(url):
                return url
        except (OSError, ValueError):
            pass
    return DEFAULT_SOURCE


def install_revision() -> Optional[str]:
    """The exact commit this CEO Pack is on (40-char SHA), read from .git with
    no subprocess, or None. Seat copies are installed at this same commit
    (Hermes' ``--ref``), so every seat runs the same version as the main agent,
    whichever branch it came from."""
    git = _git_dir()
    if git is None:
        return None
    try:
        head = (git / "HEAD").read_text(encoding="utf-8").strip()
        if re.fullmatch(r"[0-9a-f]{40}", head):
            return head
        if not head.startswith("ref:"):
            return None
        ref = head.split(":", 1)[1].strip()
        common = git
        cd = git / "commondir"
        if cd.is_file():
            common = (git / cd.read_text(encoding="utf-8").strip()).resolve()
        for base in (git, common):
            f = base / ref
            if f.is_file():
                sha = f.read_text(encoding="utf-8").strip()
                if re.fullmatch(r"[0-9a-f]{40}", sha):
                    return sha
        packed = common / "packed-refs"
        if packed.is_file():
            for line in packed.read_text(encoding="utf-8").splitlines():
                parts = line.strip().split(" ")
                if len(parts) == 2 and parts[1] == ref and re.fullmatch(r"[0-9a-f]{40}", parts[0]):
                    return parts[0]
    except (OSError, ValueError):
        return None
    return None


def seat_install_profiles(db_path: Optional[str] = None) -> list:
    """Linked seat profiles that need their own CEO Pack (the main agent
    already has it)."""
    return sorted({p for p in load(db_path).values() if p and p != MAIN_AGENT_PROFILE})


def install_commands(profiles: list, source: Optional[str] = None, revision: Optional[str] = None,
                     force: bool = False) -> dict:
    """Hermes' own commands to put CEO Pack in each seat profile, for
    PowerShell and for bash/zsh: install (pinned) + enable.

    Letting /ceo commands reply in chat (allow_gateway_injection) widens
    where plugin code can add user-role turns, so it is a separate,
    explained, opt-in block (``*_replies``), never part of the install
    lines (review #27)."""
    src = source or install_source()
    if not _SAFE_SOURCE_RE.fullmatch(src):
        src = DEFAULT_SOURCE   # never paste an unvetted string into a shell
    rev = revision if revision is not None else (install_revision() or release_tag())
    if rev and not _SAFE_REV_RE.fullmatch(rev):
        rev = None
    profiles = [p for p in profiles if isinstance(p, str) and _NAME_RE.match(p)]
    pin = (" --force" if force else "") + ((" --ref %s" % rev) if rev else "")
    key = "plugins.entries.%s.allow_gateway_injection" % PLUGIN_NAME
    if not profiles:
        return {"powershell": "", "bash": "", "powershell_replies": "", "bash_replies": "",
                "source": src, "ref": rev}
    names = ", ".join("'%s'" % p for p in profiles)
    ps = ("foreach ($p in @(%s)) {\n"
          "  hermes -p $p plugins install %s%s --enable\n"
          "}") % (names, src, pin)
    sh = ("for p in %s; do\n"
          "  hermes -p \"$p\" plugins install %s%s --enable\n"
          "done") % (" ".join(profiles), src, pin)
    ps_r = "foreach ($p in @(%s)) { hermes -p $p config set %s true }" % (names, key)
    sh_r = "for p in %s; do hermes -p \"$p\" config set %s true; done" % (" ".join(profiles), key)
    return {"powershell": ps, "bash": sh, "powershell_replies": ps_r, "bash_replies": sh_r,
            "source": src, "ref": rev}


def _profile_dir(name: str) -> Optional[Path]:
    """A profile's Hermes home, through Hermes' public ``hermes_constants``."""
    try:
        from . import hermes_host
    except ImportError:
        import hermes_host
    return hermes_host.profile_dir(name)


def check_installed(profiles: list) -> dict:
    """{profile: True/False/None}: is CEO Pack in that profile's plugins?

    Read-only: looks for a ``plugins/*/plugin.yaml`` named ceo-pack in the
    profile's home. None when Hermes can't say where the profile lives.
    """
    out = {}
    for p in profiles:
        home = _profile_dir(p)
        if home is None:
            out[p] = None
            continue
        found = False
        root = home / "plugins"
        try:
            children = list(root.iterdir()) if root.is_dir() else []
        except OSError:
            children = []
        for child in children:
            manifest = child / "plugin.yaml"
            try:
                if child.is_dir() and manifest.is_file() and re.search(
                        r"^name:\s*ceo-pack\s*$", manifest.read_text(encoding="utf-8"), re.M):
                    found = True
                    break
            except OSError:
                continue
        out[p] = found
    return out


_VERSION_RE = re.compile(r"^version:\s*['\"]?([0-9][0-9A-Za-z.\-+]*)['\"]?\s*$", re.M)


def _manifest_version(text: str) -> Optional[str]:
    m = _VERSION_RE.search(text or "")
    return m.group(1) if m else None


def own_version() -> Optional[str]:
    """The version this copy of CEO Pack runs (its own plugin.yaml)."""
    try:
        return _manifest_version((Path(__file__).resolve().parent / "plugin.yaml").read_text(encoding="utf-8"))
    except OSError:
        return None


def _installed_copy(profile: str) -> tuple:
    """(folder, manifest text) of CEO Pack in one profile's plugins, or
    (None, None) when not installed or unreadable. Read-only."""
    home = _profile_dir(profile)
    root = home / "plugins" if home is not None else None
    try:
        children = list(root.iterdir()) if root is not None and root.is_dir() else []
    except OSError:
        children = []
    for child in children:
        manifest = child / "plugin.yaml"
        try:
            if child.is_dir() and manifest.is_file():
                text = manifest.read_text(encoding="utf-8")
                if re.search(r"^name:\s*ceo-pack\s*$", text, re.M):
                    return child, text
        except OSError:
            continue
    return None, None


def installed_versions(profiles: list) -> dict:
    """{profile: version string | None}: the CEO Pack version in each
    profile's plugins (None when not installed or unreadable). Read-only."""
    return {p: _manifest_version(text) if text else None
            for p, text in ((p, _installed_copy(p)[1]) for p in profiles)}


def can_block(profiles: list) -> dict:
    """{profile: bool}: does the copy installed there have block mode? Reads
    the same marker the running agent puts in its roster snapshot."""
    out = {}
    for p in profiles:
        folder = _installed_copy(p)[0]
        try:
            out[p] = folder is not None and '"can_block": True' in (folder / "orchestration.py").read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            out[p] = False
    return out


def _vkey(version: Optional[str]) -> tuple:
    parts = []
    for piece in re.split(r"[.\-+]", version or ""):
        parts.append((0, int(piece)) if piece.isdigit() else (1, piece))
    return tuple(parts)


def outdated_profiles(versions: dict, current: Optional[str]) -> list:
    """Profiles running an older CEO Pack than this copy. Unknown versions
    are left out: the owner can't act on a guess."""
    if not current:
        return []
    return [p for p, v in (versions or {}).items() if v and _vkey(v) < _vkey(current)]
