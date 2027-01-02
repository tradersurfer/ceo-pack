/**
 * CEO Pack — Executive Workspace dashboard.
 *
 * Layout (compact pass, owner markups Nov 30, 2026): one slim top bar
 * (tabs left; CEO on/off, chat, refresh, web page and settings on the
 * right), the six KPI cards as the focal point (clickable; a card with
 * something running, stuck or waiting on you animates), a compact org
 * tree with reporting lines and a Live activity panel, team setup folded
 * behind one "Get connected" button, and a chat bar that fades when idle.
 * No fabricated data: no deltas, no Business Health panel, no invented
 * activity lines.
 *
 * Plain IIFE, no build step. Uses window.__HERMES_PLUGIN_SDK__ for React +
 * host components and SDK.fetchJSON for API calls (host auth handling);
 * registers via window.__HERMES_PLUGINS__.register("ceo-pack", ...).
 *
 * Writes: five POST routes (create / approve / reject / assign / complete) that call
 * the same tasks.py functions the chat tools call — the same lifecycle +
 * permission checks, the same registry, the same history audit. The host
 * authenticates every /api/ call, so the dashboard caller is an
 * authenticated Hermes user (the owner). Write buttons disable while their
 * request is in flight; a failed write shows the server's detail string
 * inline instead of failing silently. No write UI is rendered for actions
 * the registry forbids (Approve/Reject only on proposed Type 1 tasks,
 * Assign only on proposed/approved ones, Mark complete only on running ones).
 *
 * Runtime truth: a task's status is shown exactly as the registry holds
 * it. Assigned is not "in progress", completed is not "verified". Where a
 * timestamp is missing the UI says "unknown" — it never invents one, and
 * zero counts are shown only as real counts of an empty registry.
 *
 * Live window: the tab polls every endpoint every 30s. A seat whose last
 * registry activity is under 2 minutes old shows a live dot; a task whose
 * status changed, a seat whose activity moved, or a feed line that just
 * arrived flashes once between polls. There is no push channel — polling
 * is the mechanism, and "live" means "within the last poll".
 *
 * Chat bin (v1, web only): a docked panel beside the tab content on all 4
 * tabs — chat with a seat while watching the board. It talks to the host
 * session/chat endpoints directly through the SDK (SDK.fetchJSON for
 * GET /api/sessions, /api/sessions/{id}/messages, /api/chat/workspaces;
 * SDK.buildWsUrl for /api/ws, which mints a fresh single-use ticket per
 * connect) — zero new plugin backend routes. One shared socket, one
 * vendored NDJSON JSON-RPC client (CeoChatWire below); the session_id on
 * every event routes it to the right seat's conversation. Seat -> profile
 * comes from GET /roster; an unbound seat falls back to the main agent
 * wearing that seat's hat, stated in plain words. The gate indicator in
 * the panel header says whether this seat's profile has CEO Pack (learned
 * at runtime from session.info's tool map, never guessed from the
 * roster) — warn mode is never described as enforcement. V1 cuts:
 * reasoning streams, inline approval answering (notices link to Sessions
 * instead), voice/images/uploads, model picker, multi-session tabs, PTY.
 * Desktop gets a link-out to Sessions only (see desktop/plugin.js) —
 * ctx.rest/ctx.socket are scoped to the plugin's own backend, so Desktop
 * cannot drive the host chat wire.
 */
(function () {
  "use strict";

  var SDK = window.__HERMES_PLUGIN_SDK__;
  var REGISTRY = window.__HERMES_PLUGINS__;
  if (!SDK || !REGISTRY || typeof REGISTRY.register !== "function") return;

  var React = SDK.React;
  var h = React.createElement;
  var useState = SDK.hooks.useState;
  var useEffect = SDK.hooks.useEffect;
  var useMemo = SDK.hooks.useMemo;
  var useCallback = SDK.hooks.useCallback;
  var fetchJSON = SDK.fetchJSON;
  var C = SDK.components || {};
  // Host components with plain-DOM fallbacks, so the tab still renders if
  // an older host predates a component.
  var Card = C.Card || "div";
  var CardHeader = C.CardHeader || "div";
  var CardTitle = C.CardTitle || "div";
  var CardContent = C.CardContent || "div";
  var Badge = C.Badge || "span";
  var HostButton = C.Button || "button";
  // Olympus: every button of ours carries our own class, so the page styles
  // its buttons without reaching into the host's markup ([data-slot] etc.).
  function Button(props) {
    var p = Object.assign({}, props);
    p.className = p.className ? p.className + " ceo-btn" : "ceo-btn";
    return h(HostButton, p);
  }
  var Separator = C.Separator || "hr";
  var Input = C.Input || "input";
  var Label = C.Label || "label";
  var cn = (SDK.utils && SDK.utils.cn) || function () {
    return Array.prototype.slice.call(arguments).filter(Boolean).join(" ");
  };
  var isoTimeAgo = (SDK.utils && SDK.utils.isoTimeAgo) || function (iso) { return iso || "unknown"; };

  var API = "/api/plugins/ceo-pack";

  // Authenticated POST helper (kanban pattern): same session-token
  // handling as fetchJSON, standard RequestInit. A failed write throws
  // with the server's detail string, which the UI shows inline.
  var WRITE_TIMEOUT_MS = 25000;
  function postJSON(path, body) {
    var req = fetchJSON(API + path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}),
    });
    // A write never leaves a button stuck on "…ing": after 25 s the page
    // stops waiting, says so, and re-reads the board (the write may have
    // gone through — the live test saw exactly that with Reject).
    var timer;
    var timeout = new Promise(function (_res, rej) {
      timer = setTimeout(function () {
        rej(new Error("The dashboard didn't answer in " + Math.round(WRITE_TIMEOUT_MS / 1000) +
          " seconds. It may still have worked — the page has been refreshed, so check it."));
      }, WRITE_TIMEOUT_MS);
    });
    return Promise.race([req, timeout]).then(
      function (v) { clearTimeout(timer); return v; },
      function (e) { clearTimeout(timer); throw e; });
  }

  // Live window: what we last saw, so a seat that just moved, a task whose
  // status just changed, or a feed line that just arrived can flash once
  // instead of silently re-rendering. A seat counts as "live" when its
  // last registry activity is under 2 minutes old. Module-level on
  // purpose — it must survive re-renders, and the SDK hooks exposed here
  // do not include a ref hook.
  var LIVE_WINDOW_MS = 2 * 60 * 1000;
  var lastSeen = { tasks: {}, seats: {}, history: {} };
  var lastSeenPrimed = false;

  function isLive(iso) {
    if (!iso) return false;
    var t = new Date(iso).getTime();
    return !isNaN(t) && (Date.now() - t) < LIVE_WINDOW_MS;
  }

const STATUS_LABEL = {
    proposed: "Proposed", approved: "Approved", assigned: "Assigned",
    running: "Running", blocked: "Blocked", completed: "Completed",
    verified: "Verified", failed: "Failed", rejected: "Rejected",
  };

  // FastAPI bodies look like {"detail": "<message>"}. Pull the readable
  // message out so banners don't leak HTTP plumbing at the user.
  function parseApiErrorMessage(err) {
    var raw = (err && err.message) ? String(err.message) : String(err || "");
    var m = raw.match(/^(\d{3}):\s*(.*)$/s);
    var body = m ? m[2] : raw;
    try {
      var parsed = JSON.parse(body);
      if (parsed && typeof parsed.detail === "string") return parsed.detail;
    } catch (_e) { /* not JSON — fall through */ }
    return body || raw;
  }

  // Passkeys (Stage 2 part 1). The browser's WebAuthn API does the
  // ceremony; the server hands out one-time challenges and checks the
  // answers. Binary fields travel as base64url.
  function pkSupported() {
    return typeof window !== "undefined" && !!window.PublicKeyCredential &&
      typeof navigator !== "undefined" && !!(navigator.credentials && navigator.credentials.get) &&
      window.isSecureContext !== false;
  }
  function pageOrigin() {
    return (typeof window !== "undefined" && window.location && window.location.origin) || "";
  }
  function pageHost() {
    return (typeof window !== "undefined" && window.location && window.location.hostname) || "";
  }
  function b64uToBuf(s) {
    var t = String(s || "").replace(/-/g, "+").replace(/_/g, "/");
    while (t.length % 4) t += "=";
    var bin = atob(t), out = new Uint8Array(bin.length);
    for (var i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
    return out.buffer;
  }
  function bufToB64u(buf) {
    var bytes = new Uint8Array(buf), bin = "";
    for (var i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
    return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  }
  function pkFail(e) {
    var name = e && e.name;
    if (name === "NotAllowedError" || name === "AbortError")
      return new Error("The passkey prompt was closed or timed out, so nothing changed.");
    if (name === "InvalidStateError")
      return new Error("That passkey is already set up on this device.");
    if (name === "SecurityError")
      return new Error("This page address can't use passkeys. Run hermes dashboard again, and in the link it prints change 127.0.0.1 to localhost before you open it.");
    return e instanceof Error ? e : new Error(String(e));
  }
  function pkCreate(opt) {
    var pub = {
      challenge: b64uToBuf(opt.challenge), rp: opt.rp, timeout: opt.timeout, attestation: opt.attestation,
      user: { id: b64uToBuf(opt.user.id), name: opt.user.name, displayName: opt.user.displayName },
      pubKeyCredParams: opt.pubKeyCredParams, authenticatorSelection: opt.authenticatorSelection,
      excludeCredentials: (opt.excludeCredentials || []).map(function (c) { return { type: c.type, id: b64uToBuf(c.id) }; }),
    };
    return navigator.credentials.create({ publicKey: pub }).then(function (cred) {
      return { id: bufToB64u(cred.rawId), client_data_json: bufToB64u(cred.response.clientDataJSON),
        attestation_object: bufToB64u(cred.response.attestationObject) };
    }, function (e) { throw pkFail(e); });
  }
  function pkGet(opt) {
    var pub = {
      challenge: b64uToBuf(opt.challenge), rpId: opt.rpId, timeout: opt.timeout,
      userVerification: opt.userVerification,
      allowCredentials: (opt.allowCredentials || []).map(function (c) { return { type: c.type, id: b64uToBuf(c.id) }; }),
    };
    return navigator.credentials.get({ publicKey: pub }).then(function (cred) {
      return { id: bufToB64u(cred.rawId), client_data_json: bufToB64u(cred.response.clientDataJSON),
        authenticator_data: bufToB64u(cred.response.authenticatorData), signature: bufToB64u(cred.response.signature) };
    }, function (e) { throw pkFail(e); });
  }
  // True when this page can approve with one of the owner's passkeys.
  function canUsePasskey(pk) {
    if (!pk || !pk.count || !pkSupported()) return false;
    var host = pageHost();
    return (pk.passkeys || []).some(function (k) { return k.site === host; });
  }

  function PasskeyPanel(props) {
    var pk = props.passkeys;
    var _l = useState("");
    var label = _l[0], setLabel = _l[1];
    var host = pageHost();
    var isIp = /^[0-9.]+$/.test(host) || host.indexOf(":") !== -1;
    var keys = (pk && pk.passkeys) || [];
    var why = !pkSupported()
      ? "This window can't use passkeys. Run hermes dashboard in a terminal, and in the link it prints change 127.0.0.1 to localhost before you open it in your web browser."
      : isIp ? "Passkeys need a name, not a number, so they don't work at " + host + ". Hermes signs in one address at a time: " +
        "run hermes dashboard again, and in the link it prints change " + host + " to localhost before you open it."
      : null;
    var busy = props.busy === "passkey:add";
    return h("div", { className: "ceo-passkeys" },
      h("h3", null, "Approve with a passkey"),
      h("p", { className: "ceo-note" },
        "A passkey (Face ID, Touch ID, Windows Hello or a security key) proves an approval came from you. " +
        "The agent can't make one, even though it can read every file on this computer. While the safety check " +
        "only warns, approvals work with or without one. When blocking is on, only passkey approvals count."),
      props.error ? h("p", { className: "ceo-warn" }, "Couldn't load your passkeys: " + props.error)
        : !pk ? h("p", { className: "ceo-note" }, "Loading your passkeys…") : null,
      pk && pk.untrusted_count
        ? h("p", { className: "ceo-warn" }, pk.untrusted_count + (pk.untrusted_count === 1 ? " passkey record isn't" : " passkey records aren't") +
            " on your trusted list, so " + (pk.untrusted_count === 1 ? "it's" : "they're") +
            " ignored. If you didn't add " + (pk.untrusted_count === 1 ? "it" : "them") + ", something wrote to the task board directly.")
        : null,
      keys.length
        ? h("ul", { className: "ceo-history" }, keys.map(function (k) {
            return h("li", { key: k.id },
              h("span", null, k.label + " · " + k.site),
              h("span", { className: "ceo-history-meta" },
                " · added " + timeOrUnknown(k.created_at) + (k.last_used_at ? " · last used " + timeOrUnknown(k.last_used_at) : "")),
              why ? null : h(Button, {
                className: "ceo-reject", disabled: props.busy === "passkey:remove:" + k.id,
                onClick: function () { props.onRemove(k.id); },
              }, props.busy === "passkey:remove:" + k.id ? "Removing…" : "Remove"));
          }))
        : pk ? h("p", null, "No passkey yet.") : null,
      why ? h("p", { className: "ceo-warn" }, why)
        : h("div", { className: "ceo-passkey-add" },
            h(Input, { value: label, placeholder: "Name it, e.g. MacBook Touch ID", maxLength: 60,
              "aria-label": "Passkey name", onChange: function (e) { setLabel(e.target.value); } }),
            h(Button, { className: "ceo-approve", disabled: busy,
              onClick: function () { props.onAdd(label); setLabel(""); } },
              busy ? "Waiting for your passkey…" : keys.length ? "Add another passkey" : "Set up a passkey"),
            keys.length ? h("p", { className: "ceo-note" },
              "You'll be asked twice: once to make the new passkey, then with a passkey you already have, to OK adding it.") : null));
  }

  // Stage 2 part 2: tools on the allow list that could rewrite the safety
  // check itself. Shown only when there is something to say.
  // Stage 2 part 3: warn or block. Only the owner's passkey switches it.
  function BlockingPanel(props) {
    var s = props.settings;
    var _o = useState(false), open = _o[0], setOpen = _o[1];
    var _d = useState(null), dry = _d[0], setDry = _d[1];
    var _e = useState(null), err = _e[0], setErr = _e[1];
    if (!s) return null;
    var busy = props.busy === "gate:mode";
    var noKey = "Open the dashboard in your browser, at the address where your passkey works, to change this.";
    // An agent that was already running when its copy was updated still runs the old one.
    var seats = s.seat_agents || [];
    var restart = seats.length
      ? h("p", { className: "ceo-note" }, "Blocking only works in agents started since their last myCEO Pack update. If you haven't " +
          "restarted these since then, do it now: " + seats.join(", ") + ".")
      : null;
    if (s.blocking) {
      return h("div", { className: "ceo-passkeys ceo-blocking" },
        h("h3", null, "Safety check: blocking is on"),
        h("p", null, "Anything that changes things outside the chat waits until you approve that exact action with your " +
          "passkey, except the low-risk actions you let run without asking. Opening a bank, tax, payroll or bookkeeping file waits " +
          "too. Each approval works once, for 10 minutes."),
        restart,
        props.canSign
          ? h(Button, { className: "ceo-reject", disabled: busy, onClick: function () { props.onMode("warn"); } },
              busy ? "Waiting for your passkey…" : "Turn off blocking, with my passkey")
          : h("p", { className: "ceo-note" }, noKey));
    }
    function look() {
      setOpen(true); setErr(null);
      fetchJSON(API + "/gate/dry-run").then(setDry, function (e) { setErr(parseApiErrorMessage(e)); });
    }
    var blockers = s.blockers || [];
    return h("div", { className: "ceo-passkeys ceo-blocking" },
      h("h3", null, "Safety check: warns only"),
      h("p", null, "Right now myCEO Pack notes risky actions but doesn't stop them. With blocking on, anything that changes " +
        "things outside the chat, or opens a bank, tax, payroll or bookkeeping file, waits until you approve it here with your passkey."),
      !open
        ? h(Button, { onClick: look }, "See what blocking would pause")
        : h("div", null,
            err ? h("p", { className: "ceo-warn" }, "Couldn't load the last 7 days: " + err)
              : !dry ? h("p", { className: "ceo-note" }, "Looking at the last 7 days…")
              : dry.tools.length
                ? h("div", null,
                    h("p", null, "In the last 7 days, blocking would have paused " + dry.total + (dry.total === 1 ? " action:" : " actions:")),
                    h("ul", { className: "ceo-history ceo-dry-run" }, dry.tools.map(function (t) {
                      return h("li", { key: t.tool }, h("span", null, t.tool),
                        h("span", { className: "ceo-history-meta" }, " · " + t.count + (t.count === 1 ? " time" : " times")));
                    })),
                    h("p", { className: "ceo-note" }, "You can let the low-risk ones, like making an image, run without asking: " +
                      "tick them under Low-risk actions, below."))
                : h("p", null, "Nothing would have been paused in the last 7 days." +
                    (s.policy === "strict" ? "" : " That can change once your gate policy is strict, because strict checks many more tools.")),
            blockers.length
              ? h("div", null,
                  h("p", { className: "ceo-warn" }, "Before you can turn on blocking:"),
                  h("ul", null, blockers.map(function (b, i) { return h("li", { key: String(i) }, b); })))
              : props.canSign
                ? h("div", null, restart,
                    h(Button, { className: "ceo-approve", disabled: busy, onClick: function () { props.onMode("block"); } },
                      busy ? "Waiting for your passkey…" : "Turn on blocking, with my passkey"))
                : h("p", { className: "ceo-warn" }, "Set up a passkey above first. Without one, nobody could approve anything.")));
  }

  // Low-risk actions the owner can let through with one passkey tap, so
  // blocking doesn't ask about every picture or saved note.
  function LowRiskPanel(props) {
    var s = props.settings;
    var list = (s && s.low_risk) || [];
    var saved = [].concat.apply([], list.filter(function (r) { return r.on; }).map(function (r) { return r.tools; }));
    var _p = useState(null), picked = _p[0], setPicked = _p[1];
    if (!s || !list.length || (!props.canSign && !saved.length)) return null;
    var now = picked || saved;
    var busy = props.busy === "gate:allow";
    var changed = now.slice().sort().join() !== saved.slice().sort().join();
    var kept = s.signed_risky || [];   // the other list on this page is signed in the same record
    function flip(tools) {
      setPicked(now.indexOf(tools[0]) === -1 ? now.concat(tools) : now.filter(function (t) { return tools.indexOf(t) === -1; }));
    }
    return h("div", { className: "ceo-passkeys ceo-low-risk" },
      h("h3", null, "Low-risk actions"),
      h("p", null, "Tick what your agents can do without asking you each time. Spending, sending, deleting and opening " +
        "financial files always ask."),
      h("ul", null, list.map(function (r) {
        return h("li", { key: r.tools[0] },
          h("label", null,
            h("input", { type: "checkbox", checked: now.indexOf(r.tools[0]) !== -1, disabled: busy || !props.canSign,
              onChange: function () { flip(r.tools); } }),
            h("span", null, r.label, h("span", { className: "ceo-history-meta" }, " · " + r.note))));
      })),
      props.canSign
        ? h(Button, { className: "ceo-approve", disabled: busy || !changed,
            onClick: function () { props.onSign(kept.concat(now)); } },
            busy ? "Waiting for your passkey…" : changed ? "Save, with my passkey" : "Saved")
        : h("p", { className: "ceo-note" }, "To change this, open the dashboard where your passkey works."));
  }

  function SafetyPanel(props) {
    var s = props.settings;
    if (props.error) return h("p", { className: "ceo-warn" }, "Couldn't load your safety settings: " + props.error);
    if (!s) return null;
    // The allow list only does anything under the strict policy.
    var strict = s.policy === "strict" || s.signed_mode === "block";
    var risky = strict ? (s.risky_tools || []) : [], signed = s.signed_risky || [];
    var low = (s.signed_allow || []).filter(function (t) { return signed.indexOf(t) === -1; });   // the low-risk list stays as signed
    var unsigned = risky.filter(function (t) { return !t.signed; }).map(function (t) { return t.tool; });
    if (!risky.length && !signed.length && !s.invalid_count) return null;
    var busy = props.busy === "gate:allow";
    return h("div", { className: "ceo-passkeys" },
      h("h3", null, "Tools that can get around the safety check"),
      s.invalid_count
        ? h("p", { className: "ceo-warn" }, "Some saved safety settings weren't signed by your passkey, so they're ignored. " +
            "If you didn't expect this, something wrote to the task board directly.")
        : null,
      unsigned.length
        ? h("div", null,
            h("p", { className: "ceo-warn" }, "Your settings let the agent use " + unsigned.join(", ") + " without asking. " +
              "A tool like that can run commands or change files, including the safety check's own files. " +
              "If you allow it, the safety check can no longer protect you."),
            h("p", { className: "ceo-note" }, props.canSign
              ? "It still counts as needing your OK until you allow it with your passkey."
              : "It still counts as needing your OK. To allow it, set up a passkey above first."),
            props.canSign
              ? h(Button, { className: "ceo-reject", disabled: busy,
                  onClick: function () { props.onSign(low.concat(signed, unsigned)); } },
                  busy ? "Waiting for your passkey…" : "Allow anyway, with my passkey")
              : null)
        : null,
      signed.length
        ? h("div", null,
            h("p", { className: "ceo-warn" }, "You allowed " + signed.join(", ") + " without asking. " +
              "While that stands, the safety check can't fully protect you."),
            props.canSign
              ? h(Button, { className: "ceo-approve", disabled: busy, onClick: function () { props.onSign(low); } },
                  busy ? "Waiting for your passkey…" : "Stop allowing")
              : h("p", { className: "ceo-note" }, "To stop, open the dashboard where your passkey works."))
        : null);
  }

  function timeOrUnknown(iso) {
    if (!iso) return "unknown";
    try { return isoTimeAgo(iso); } catch (_e) { return iso; }
  }

  // Seats that have never had a task or chat say so in plain words.
  function lastActiveText(iso) {
    return iso ? timeOrUnknown(iso) : "no activity yet";
  }

// --- BEGIN CeoChatWire ---
// Vendored NDJSON JSON-RPC client for the host /api/ws sidecar. The plugin
// is a plain IIFE and cannot import @hermes/shared, so the minimal client
// lives here (~200 lines, no dependencies): request/response matching by
// id, event dispatch by type, heartbeat, bounded reconnect with gap replay.
//
// Wire facts (verified against ~/workspace/hermes-agent-work):
// - tui_gateway/ws.py: "newline-delimited JSON-RPC both ways". Outbound
//   frames are {"jsonrpc":"2.0","id","method","params"} + "\n"; inbound
//   text is split on "\n". A frame with an id is a response; a frame with
//   method "event" is a notification whose params ARE the GatewayEvent
//   ({type, session_id, seq, payload}); a frame with an id AND a method is
//   a server->client request, answered -32601 here (the bin never answers
//   approvals in v1, and the backend must not wait out its deadline).
// - Auth: the URL comes from SDK.buildWsUrl("/api/ws") — async, mints a
//   FRESH single-use ticket per connect in gated mode (TTL 30s). Never
//   hand-roll the URL, never read window.__HERMES_SESSION_TOKEN__.
// - Heartbeat: gateway.ping every 15s (DEFAULT_HEARTBEAT_INTERVAL_MS);
//   a missed ping drops the socket so the reconnect path runs.
// - Reconnect: bounded redial budget (5 attempts, 1s/2s/4s/8s/16s), then
//   "failed" with a manual Retry. Per-session seq watermarks survive the
//   drop (module-level lastSeq); on reconnect each known session replays
//   via session.events.since, and a truncated replay re-resumes.
// - Close codes: 4401 sign-in expired, 4403 not allowed / host-origin
//   mismatch, 4404 chat disabled (chat_ws.py) — mapped to plain words,
//   never shown as bare codes.
function createCeoChatWire(deps) {
  var WebSocketCtor = deps.WebSocketCtor;
  var buildWsUrl = deps.buildWsUrl;
  var onEvent = deps.onEvent || function () {};
  var onState = deps.onState || function () {};
  var onReplayGap = deps.onReplayGap || function () {};
  var setTimeoutFn = deps.setTimeout || setTimeout;
  var clearTimeoutFn = deps.clearTimeout || clearTimeout;
  var setIntervalFn = deps.setInterval || setInterval;
  var clearIntervalFn = deps.clearInterval || clearInterval;
  var requestTimeoutMs = deps.requestTimeoutMs || 120000;
  var heartbeatMs = deps.heartbeatMs == null ? 15000 : deps.heartbeatMs;
  var maxRetries = deps.maxRetries == null ? 5 : deps.maxRetries;
  var backoffBaseMs = deps.backoffBaseMs || 1000;

  var nextId = 0;
  var pending = {};
  var ws = null;
  var buf = "";
  var state = "closed";
  var manualClose = false;
  var retryCount = 0;
  var retryTimer = null;
  var heartbeatTimer = null;
  var lastSeq = {};
  var replayEpoch = null;
  var knownSessions = {};
  var lastBanner = null;

  function setState(s, detail) { state = s; onState(s, detail || null); }
  function stopHeartbeat() {
    if (heartbeatTimer) { clearIntervalFn(heartbeatTimer); heartbeatTimer = null; }
  }

  function sendFrame(frame) {
    if (!ws || ws.readyState !== 1) return false;
    try { ws.send(JSON.stringify(frame) + "\n"); return true; }
    catch (_e) { return false; }
  }

  function request(method, params, opts) {
    var timeoutMs = (opts && opts.timeoutMs) || requestTimeoutMs;
    return new Promise(function (resolve, reject) {
      if (!ws || ws.readyState !== 1) { reject(new Error("not connected")); return; }
      var id = "w" + (++nextId);
      var timer = setTimeoutFn(function () {
        if (pending[id]) { delete pending[id]; reject(new Error("request timed out: " + method)); }
      }, timeoutMs);
      pending[id] = { resolve: resolve, reject: reject, timer: timer };
      if (!sendFrame({ jsonrpc: "2.0", id: id, method: method, params: params || {} })) {
        clearTimeoutFn(timer); delete pending[id];
        reject(new Error("not connected"));
      }
    });
  }

  function handleLine(line) {
    var frame;
    try { frame = JSON.parse(line); } catch (_e) { return; }
    if (!frame || typeof frame !== "object") return;
    if (frame.method === "event" && frame.params && typeof frame.params.type === "string") {
      var ev = frame.params;
      if (ev.session_id && typeof ev.seq === "number") {
        lastSeq[ev.session_id] = Math.max(lastSeq[ev.session_id] || 0, ev.seq);
      }
      if (ev.type === "gateway.ready" && ev.payload && ev.payload.replay_epoch) replayEpoch = ev.payload.replay_epoch;
      if (ev.type === "session.replay_gap") { onReplayGap(ev.session_id || null); return; }
      onEvent(ev);
      return;
    }
    if (frame.id !== undefined && frame.id !== null) {
      if (frame.method && !frame.result && !frame.error) {
        sendFrame({ jsonrpc: "2.0", error: { code: -32601, message: "Method not found" }, id: frame.id });
        return;
      }
      var p = pending[frame.id];
      if (!p) return;
      delete pending[frame.id];
      clearTimeoutFn(p.timer);
      if (frame.error) {
        var rpcErr = new Error((frame.error && frame.error.message) || "request failed");
        rpcErr.code = frame.error.code;
        p.reject(rpcErr);
      }
      else p.resolve(frame.result);
    }
  }

  // Hermes 0.23.x sends each frame as its own WebSocket message with NO
  // trailing newline (checked live on 0.23.3, Nov 29). Newline-split what
  // arrives, then treat a leftover that parses as one whole JSON frame as
  // complete. A real partial frame doesn't parse, so it stays buffered
  // until the rest arrives. Without this the client never read a reply:
  // every request timed out ("request timed out: session.create").
  function onMessage(data) {
    buf += data;
    var lines = buf.split("\n");
    buf = lines.pop();
    for (var i = 0; i < lines.length; i++) {
      if (lines[i]) handleLine(lines[i]);
    }
    var rest = buf.trim();
    if (rest && rest.charAt(0) === "{" && rest.charAt(rest.length - 1) === "}") {
      var whole = true;
      try { JSON.parse(rest); } catch (_e) { whole = false; }
      if (whole) { buf = ""; handleLine(rest); }
    }
  }

  function startHeartbeat() {
    stopHeartbeat();
    if (!heartbeatMs) return;
    heartbeatTimer = setIntervalFn(function () {
      request("gateway.ping", {}, { timeoutMs: 10000 }).then(null, function () {
        try { if (ws) ws.close(); } catch (_e) {}
      });
    }, heartbeatMs);
  }

  function scheduleReconnect() {
    if (retryCount >= maxRetries) {
      setState("failed", { message: lastBanner || "Couldn't reach the gateway — check it's running, then reopen chat." });
      return;
    }
    var delay = backoffBaseMs * Math.pow(2, retryCount);
    retryCount += 1;
    setState("retrying", { attempt: retryCount });
    retryTimer = setTimeoutFn(function () { retryTimer = null; connect(); }, delay);
  }

  function failConnect() {
    if (manualClose) { setState("closed"); return; }
    scheduleReconnect();
  }

  function replayKnown() {
    Object.keys(knownSessions).forEach(function (sid) {
      var prof = knownSessions[sid].profile;
      var params = { session_id: sid, last_seen: lastSeq[sid] || 0 };
      if (prof) params.profile = prof;
      if (replayEpoch) params.replay_epoch = replayEpoch;
      request("session.events.since", params).then(function (res) {
        if (!res) return;
        if (res.truncated) { onReplayGap(sid); return; }
        (res.events || []).forEach(function (ev) {
          if (ev && typeof ev.type === "string") { ev.replayed = true; onEvent(ev); }
        });
        if (typeof res.latest_seq === "number") lastSeq[sid] = Math.max(lastSeq[sid] || 0, res.latest_seq);
      }, function () { /* replay is best-effort; a gap re-resumes instead */ });
    });
  }

  function connect() {
    if (state === "open" || state === "connecting") return;
    manualClose = false;
    if (retryTimer) { clearTimeoutFn(retryTimer); retryTimer = null; }
    setState("connecting");
    var p;
    try { p = buildWsUrl("/api/ws"); }
    catch (err) { failConnect(); return; }
    Promise.resolve(p).then(function (url) {
      if (manualClose) return;
      var socket;
      try { socket = new WebSocketCtor(url); }
      catch (err) { failConnect(); return; }
      ws = socket;
      socket.onopen = function () {
        retryCount = 0;
        lastBanner = null;
        setState("open");
        startHeartbeat();
        replayKnown();
      };
      socket.onmessage = function (ev) { onMessage(ev.data || ""); };
      socket.onerror = function () { /* onclose carries the outcome */ };
      socket.onclose = function (ev) {
        stopHeartbeat();
        ws = null;
        buf = "";
        var code = ev && ev.code;
        if (manualClose) { setState("closed"); return; }
        if (code === 4401) {
          lastBanner = "Your sign-in expired — reconnect";
          setState("failed", { code: 4401, message: lastBanner });
          return;
        }
        if (code === 4403) {
          lastBanner = "Chat isn't available right now.";
          setState("failed", { code: 4403, message: lastBanner });
          return;
        }
        if (code === 4404) {
          lastBanner = "Chat is disabled on this gateway.";
          setState("failed", { code: 4404, message: lastBanner });
          return;
        }
        scheduleReconnect();
      };
    }, function () { failConnect(); });
  }

  function close() {
    manualClose = true;
    if (retryTimer) { clearTimeoutFn(retryTimer); retryTimer = null; }
    stopHeartbeat();
    Object.keys(pending).forEach(function (id) {
      clearTimeoutFn(pending[id].timer);
      pending[id].reject(new Error("closed"));
    });
    pending = {};
    if (ws) { try { ws.close(); } catch (_e) {} ws = null; }
    setState("closed");
  }

  function manualRetry() { retryCount = 0; lastBanner = null; connect(); }
  function noteSession(sessionId, profile) { if (sessionId) knownSessions[sessionId] = { profile: profile || null }; }
  function forgetSession(sessionId) { delete knownSessions[sessionId]; delete lastSeq[sessionId]; }

  return {
    connect: connect, request: request, close: close, manualRetry: manualRetry,
    noteSession: noteSession, forgetSession: forgetSession,
    getState: function () { return state; },
    getLastSeq: function (sid) { return lastSeq[sid] || 0; },
  };
}
// --- END CeoChatWire ---

  // --- Chat bin state (web v1) ---------------------------------------------
  // Module-level on purpose: the panel stays mounted (hidden, not
  // unmounted) when collapsed, and the socket + conversations live for the
  // tab's lifetime. The React component mirrors this store into its render
  // via chatNotify(); the wire callbacks read the store at call time, so
  // there are no stale closures.
  var CHAT_SDK_MIN = "1.1.0";
  var CHAT_RECENT_FIRST = 5;
  var CHAT_RECENT_PAGE = 20;
  var CHAT_HISTORY_RENDER = 50;
  var CHAT_HISTORY_PAGE = 50;
  // Opening a chat should take seconds. Two minutes of a locked composer
  // read as "send does nothing", so a stalled create gives up sooner and
  // says why.
  var CHAT_CREATE_TIMEOUT_MS = 45000;
  // After the wire's quick retries give up, try again this often.
  var CHAT_RECONNECT_MS = 15000;

  var chatStore = {
    client: null,
    seat: null,
    seats: [],
    headSeat: "CEO",
    convs: {},
    recents: {},
    sessionSeats: {},
    conn: "closed",
    banner: null,
    listeners: [],
    // Set by the page so a chat turn refreshes the board and org chart
    // right away instead of waiting for the 30 s poll.
    onRegistryChange: null,
  };
  var chatMsgSeq = 0;
  var chatBodyEl = null;
  var chatAtBottom = true;

  function chatNotify() {
    chatStore.listeners.slice().forEach(function (fn) { try { fn(); } catch (_e) {} });
  }

  function sdkAtLeast(v, min) {
    function parts(s) {
      return String(s).split(".").map(function (x) { var n = parseInt(x, 10); return isNaN(n) ? 0 : n; });
    }
    var a = parts(v), b = parts(min);
    for (var i = 0; i < Math.max(a.length, b.length); i++) {
      var x = a[i] || 0, y = b[i] || 0;
      if (x !== y) return x > y;
    }
    return true;
  }

  // The SDK is a spike (sdk.d.ts header) — pin the contract at load. If the
  // host predates buildWsUrl or the 1.1.0 contract, the panel says so
  // instead of crashing. No method beyond fetchJSON / buildWsUrl is used.
  function chatSdkOk() {
    // Hermes Desktop hands in its own gateway client (desktop/plugin.js).
    if (SDK && typeof SDK.createChatClient === "function") return true;
    if (!SDK || typeof SDK.buildWsUrl !== "function" || typeof SDK.fetchJSON !== "function") return false;
    if (typeof WebSocket !== "function") return false;
    if (typeof SDK.sdkVersion !== "string") return false;
    return sdkAtLeast(SDK.sdkVersion, CHAT_SDK_MIN);
  }

  function chatUuid() {
    try {
      if (typeof crypto !== "undefined" && crypto.randomUUID) return crypto.randomUUID();
    } catch (_e) {}
    return "chat-" + Date.now().toString(36) + "-" + Math.floor(Math.random() * 1e9).toString(36);
  }

  function chatSeatNode(seat, seats) {
    var list = seats || chatStore.seats || [];
    for (var i = 0; i < list.length; i++) if (list[i].seat === seat) return list[i];
    return null;
  }

  function chatSeatDisplay(seat) {
    var node = chatSeatNode(seat);
    return (node && node.display_name) || seat;
  }

  function chatSeatProfile(seat, conv) {
    var node = chatSeatNode(seat);
    if (!node || !node.profile) return null;
    if (conv && conv.useFallback) return null;
    return node.profile;
  }

  function chatNewConv() {
    return {
      sessionId: null, title: null, model: null,
      hasCeoPack: null,
      messages: [],
      running: false, creating: false, loadingEarlier: false,
      stream: null,
      toolRows: {},
      subagentRows: {},
      approvalNoteId: null,
      loadedCount: 0, totalCount: 0, hasMore: false, earlierLoaded: 0,
      loadedRowIds: {},
      failedSend: null, failedReason: null, goneRetried: false, useFallback: false,
      awaitingReply: false,
    };
  }

  function chatConv(seat) {
    if (!chatStore.convs[seat]) chatStore.convs[seat] = chatNewConv();
    return chatStore.convs[seat];
  }

  function chatAddMsg(seat, msg) {
    var conv = chatConv(seat);
    msg.id = "m" + (++chatMsgSeq);
    conv.messages.push(msg);
    return msg;
  }

  function chatFindMsg(conv, id) {
    for (var i = 0; i < conv.messages.length; i++) if (conv.messages[i].id === id) return conv.messages[i];
    return null;
  }

  function chatRemoveMsg(conv, id) {
    conv.messages = conv.messages.filter(function (m) { return m.id !== id; });
  }

  // session.info's tool map (SessionLiveInfo.tools: Record<string, string[]>)
  // is the ONLY source for "does this seat have CEO Pack". Keys may be tool
  // names or groups, so both keys and values are checked for ceo_*. null =
  // the map hasn't arrived yet; false = the map arrived with no ceo_ tools.
  function chatHasCeoPack(info) {
    if (!info || !info.tools) return null;
    var tools = info.tools;
    var keys = Object.keys(tools);
    for (var i = 0; i < keys.length; i++) {
      if (keys[i].indexOf("ceo_") === 0) return true;
      var vals = tools[keys[i]];
      if (vals && vals.length) {
        for (var j = 0; j < vals.length; j++) {
          if (typeof vals[j] === "string" && vals[j].indexOf("ceo_") === 0) return true;
        }
      }
    }
    return false;
  }

  function chatApplyInfo(conv, info) {
    if (!info) return;
    if (info.model) conv.model = info.provider ? (info.provider + "/" + info.model) : info.model;
    var has = chatHasCeoPack(info);
    if (has !== null) conv.hasCeoPack = has;
    if (info.title) conv.title = info.title;
  }

  // Transcript rows (TranscriptMessage) -> bin messages. Hidden rows are
  // off-screen sends, not user-visible chat. Reasoning sidecars are cut in
  // v1. Tool rows render as compact rows. A row with images and no text
  // renders as "[image]".
  function chatMapTranscript(messages) {
    var out = [];
    (messages || []).forEach(function (m) {
      if (!m) return;
      if (m.display_kind === "hidden") return;
      var base = { rowId: (m.row_id == null ? null : m.row_id) };
      if (m.role === "user") {
        if (m.text) out.push(Object.assign({ role: "user", text: m.text }, base));
        return;
      }
      if (m.role === "assistant") {
        if (m.reasoning && !m.text) return;
        if (m.text) out.push(Object.assign({ role: "assistant", text: m.text }, base));
        else if (typeof m.content === "string" && m.content) out.push(Object.assign({ role: "assistant", text: m.content }, base));
        return;
      }
      if (m.role === "tool" || (m.tool_call_id && m.name)) {
        out.push(Object.assign({ role: "tool", name: m.name || "tool", status: "done" }, base));
        return;
      }
      if (m.text) { out.push(Object.assign({ role: "assistant", text: m.text }, base)); return; }
      var imgs = m.inline_images || (m.display_metadata && m.display_metadata.inline_images);
      if (imgs) out.push(Object.assign({ role: "notice", text: "[image]" }, base));
    });
    return out;
  }

  // Event dispatch. Every event carries session_id, which routes it to the
  // right seat's conversation — including seats the user isn't looking at,
  // so a turn started on one seat keeps streaming while another is open.
  function chatOnEvent(ev) {
    var sid = ev.session_id || null;
    // Only this bar's own chats. In Hermes Desktop the event stream also
    // carries the user's other chats, which must never show up here.
    if (sid && !chatStore.sessionSeats[sid]) return;
    var seat = (sid && chatStore.sessionSeats[sid]) || chatStore.seat;
    if (!seat) return;
    var conv = chatConv(seat);
    if (sid && conv.sessionId && sid !== conv.sessionId) return;
    var p = ev.payload || {};
    switch (ev.type) {
      case "gateway.ready":
        break;
      case "message.start":
        conv.running = true;
        conv.stream = null;
        break;
      case "message.delta": {
        var text = (p.rendered != null ? p.rendered : p.text);
        if (text == null || text === "") break;
        if (!conv.stream || conv.stream.turnId !== (p.turn_id || null) || conv.stream.segment !== (p.segment == null ? null : p.segment)) {
          conv.stream = { msgId: null, turnId: p.turn_id || null, segment: p.segment == null ? null : p.segment, applied: 0 };
          conv.stream.msgId = chatAddMsg(seat, { role: "assistant", text: "" }).id;
        }
        var st = conv.stream;
        var chunk = text;
        if (typeof p.offset === "number" && p.offset < st.applied) {
          chunk = text.slice(st.applied - p.offset);
        }
        if (chunk) {
          st.applied += chunk.length;
          var target = chatFindMsg(conv, st.msgId);
          if (target) target.text += chunk;
        }
        conv.running = true;
        break;
      }
      case "message.complete":
        conv.running = false;
        conv.stream = null;
        if (conv.awaitingReply) {
          conv.awaitingReply = false;
          chatRecordTurn(seat, conv.sessionId || sid, "", "done");
        }
        break;
      case "message.interim":
        if (p.text) chatAddMsg(seat, { role: "notice", text: p.text });
        break;
      case "session.info":
        chatApplyInfo(conv, p);
        break;
      case "session.title":
        if (p.title) conv.title = p.title;
        break;
      case "tool.start": {
        var row = chatAddMsg(seat, { role: "tool", name: p.name || "tool", status: "running" });
        if (p.tool_id) conv.toolRows[p.tool_id] = row.id;
        break;
      }
      case "tool.progress":
        break;
      case "tool.complete": {
        var done = p.tool_id && conv.toolRows[p.tool_id] ? chatFindMsg(conv, conv.toolRows[p.tool_id]) : null;
        if (done) {
          done.status = "done";
          if (typeof p.duration_s === "number") done.duration = Math.round(p.duration_s * 10) / 10;
        }
        break;
      }
      case "subagent.start": {
        var goal = (p.goal && String(p.goal).length > 60) ? String(p.goal).slice(0, 60) + "…" : (p.goal || "");
        var note = chatAddMsg(seat, {
          role: "notice",
          text: chatSeatDisplay(seat) + " asked a helper" + (goal ? ": " + goal : "…"),
        });
        if (p.subagent_id) conv.subagentRows[p.subagent_id] = note.id;
        break;
      }
      case "subagent.complete": {
        var nId = p.subagent_id && conv.subagentRows[p.subagent_id];
        var n = nId ? chatFindMsg(conv, nId) : null;
        if (n) n.text = chatSeatDisplay(seat) + "'s helper finished.";
        break;
      }
      case "subagent.progress":
      case "subagent.tool":
        break;
      case "approval.request":
      case "clarify.request":
        if (!conv.approvalNoteId) {
          conv.approvalNoteId = chatAddMsg(seat, {
            role: "notice", kind: "approval",
            text: "The agent is asking for approval — open in Sessions to answer.",
            link: "/sessions",
          }).id;
        }
        break;
      case "approval.settled":
      case "clarify.settled":
        if (conv.approvalNoteId) {
          chatRemoveMsg(conv, conv.approvalNoteId);
          conv.approvalNoteId = null;
        }
        break;
      case "error":
        chatAddMsg(seat, { role: "notice", kind: "error", text: (p.message || p.text || "Something went wrong.") });
        conv.running = false;
        conv.stream = null;
        break;
      default:
        break;
    }
    chatNotify();
  }

  // --- Chat bin REST + RPC actions -----------------------------------------
  function chatWorkspaceCwd(profile) {
    var url = "/api/chat/workspaces" + (profile ? "?profile=" + encodeURIComponent(profile) : "");
    return fetchJSON(url).then(function (res) {
      return (res && res.default_cwd) ? res.default_cwd : null;
    }, function () { return null; });
  }

  // Chat -> registry. Every turn is mirrored to the task board: the first
  // message of a chat opens a task for the seat, later turns log activity,
  // which is what lights the seat's Live dot. Best effort — a registry
  // failure never blocks the chat itself.
  function chatRecordTurn(seat, sessionId, text, phase) {
    if (!seat || !sessionId) return;
    postJSON("/chat/turn", { seat: seat, session_id: sessionId, text: text || "", phase: phase }).then(function () {
      if (chatStore.onRegistryChange) chatStore.onRegistryChange();
    }, function () { /* the chat still works; the board catches up on the next turn */ });
  }

  function chatPlainError(msg) {
    if (/timed out: session\.create/i.test(msg)) {
      return "Hermes didn't open a chat within " + Math.round(CHAT_CREATE_TIMEOUT_MS / 1000) +
        " seconds. It may be busy finishing another session. Press Retry in a moment.";
    }
    if (/timed out/i.test(msg)) return "Hermes didn't answer in time. Press Retry in a moment.";
    if (/not connected/i.test(msg)) return "Not connected to Hermes. Press Retry once the dot is green.";
    return msg || "Something went wrong.";
  }

  function chatLazyCreate(seat, done) {
    var conv = chatConv(seat);
    var profile = chatSeatProfile(seat, conv);
    chatWorkspaceCwd(profile).then(function (cwd) {
      var params = { source: "ceo-pack", idempotency_key: chatUuid(), close_on_disconnect: false };
      if (profile) params.profile = profile;
      if (cwd) params.cwd = cwd;
      chatStore.client.request("session.create", params, { timeoutMs: CHAT_CREATE_TIMEOUT_MS }).then(function (res) {
        conv.sessionId = res.session_id;
        chatStore.sessionSeats[res.session_id] = seat;
        chatStore.client.noteSession(res.session_id, profile);
        chatApplyInfo(conv, res.info);
        if (res.messages && res.messages.length) {
          conv.messages = chatMapTranscript(res.messages).slice(-CHAT_HISTORY_RENDER);
          conv.loadedCount = conv.messages.length;
          conv.totalCount = res.message_count || conv.messages.length;
          conv.hasMore = (res.message_count || 0) > CHAT_HISTORY_RENDER;
        }
        done(null);
      }, function (err) { done(err); });
    });
  }

  function chatCreateFailed(seat, text, err) {
    var conv = chatConv(seat);
    var msg = parseApiErrorMessage(err);
    conv.failedSend = text;
    if (/profile/i.test(msg) && /not found|does not exist|no such|unknown/i.test(msg)) {
      chatAddMsg(seat, {
        role: "notice", kind: "error", action: "fallback", seat: seat,
        text: "That profile doesn't exist anymore — " + msg,
      });
    } else {
      conv.failedReason = "Couldn't start a chat with " + chatSeatDisplay(seat) + ". " + chatPlainError(msg);
      chatArmAutoRetry(conv, msg);
      // In Hermes Desktop, a seat's own agent can always be opened as a
      // normal Hermes chat, even if this bar can't reach it.
      var prof = chatSeatProfile(seat, conv);
      if (prof && typeof SDK.openSeatChat === "function" && !conv.offeredNative) {
        conv.offeredNative = true;
        chatAddMsg(seat, { role: "notice", action: "native", seat: seat, profile: prof,
          text: "You can also talk to " + chatSeatDisplay(seat) + " in a regular Hermes chat." });
      }
    }
    chatNotify();
  }

  // A send that failed for a passing reason (timeout, connection) tries
  // again on its own every 15 s while the connection is up, a few times,
  // and right away when the network comes back. The live test dropped the
  // network for a while: the 45 s give-up fired, and nothing ever re-sent
  // because the socket itself never closed. Retry stays available too.
  var CHAT_AUTO_RETRY_MAX = 8;
  function chatArmAutoRetry(conv, msg) {
    if (/timed out|not connected|network|disconnect|closed/i.test(String(msg || ""))) {
      conv.autoRetry = (conv.autoRetry || 0) + 1;
    } else {
      conv.autoRetry = 0;
    }
  }

  function chatAutoRetryTick() {
    if (!chatStore.client || chatStore.conn !== "open") return;
    Object.keys(chatStore.convs).forEach(function (seatKey) {
      var c = chatStore.convs[seatKey];
      if (!c || !c.failedSend || c.running || c.creating) return;
      if (!c.failedOffline && !(c.autoRetry > 0 && c.autoRetry <= CHAT_AUTO_RETRY_MAX)) return;
      chatSend(seatKey, c.failedSend, true);
    });
  }

  function chatSubmit(seat, text) {
    var conv = chatConv(seat);
    var profile = chatSeatProfile(seat, conv);
    var params = { session_id: conv.sessionId, text: text, title_preview: String(text).slice(0, 60) };
    if (profile) params.profile = profile;
    conv.running = true;
    conv.failedSend = null;
    conv.failedReason = null;
    chatNotify();
    chatStore.client.request("prompt.submit", params).then(function () {
      conv.autoRetry = 0;
      // The reply arrives as events. Mirror the turn to the board now.
      conv.awaitingReply = true;
      chatRecordTurn(seat, params.session_id, text, "submit");
    }, function (err) {
      conv.running = false;
      conv.stream = null;
      var msg = parseApiErrorMessage(err);
      if (/session/i.test(msg) && /not found|deleted|archived|gone|expired/i.test(msg) && !conv.goneRetried) {
        conv.goneRetried = true;
        var oldSid = conv.sessionId;
        conv.sessionId = null;
        if (oldSid) { delete chatStore.sessionSeats[oldSid]; chatStore.client.forgetSession(oldSid); }
        chatAddMsg(seat, { role: "notice", text: "That chat couldn't be reopened — started a new one." });
        chatSend(seat, text, true);
        return;
      }
      conv.goneRetried = false;
      conv.failedSend = text;
      conv.failedReason = "Message not sent. " + chatPlainError(msg);
      chatArmAutoRetry(conv, msg);
      chatNotify();
    });
  }

  // Slash commands typed in the bar run as commands, the way the Hermes
  // chat runs them (slash.exec, then command.dispatch for skills and
  // bundles) — never as plain text to the model. The live test sent
  // "/ceo on" as a message and got an essay back.
  function chatShowCommandOutput(seat, text) {
    chatAddMsg(seat, { role: "assistant", text: String(text || "(no output)") });
    chatNotify();
  }

  function chatApplyDirective(seat, res, depth) {
    var conv = chatConv(seat);
    res = res || {};
    var type = res.type;
    if (type === "send" || type === "skill") {
      if (res.display) chatAddMsg(seat, { role: "notice", text: res.display });
      if (res.message) { chatSubmit(seat, res.message); return; }
    } else if (type === "alias" && res.target && depth < 3) {
      chatRunSlash(seat, "/" + String(res.target).replace(/^\//, ""), depth + 1);
      return;
    } else if (type === "prefill") {
      chatAddMsg(seat, { role: "notice", text: (res.display || res.message || "") + " — type the rest and send." });
    } else if (res.output != null || res.notice) {
      chatShowCommandOutput(seat, [res.output, res.warning, res.notice].filter(Boolean).join("\n\n"));
      if (chatStore.onRegistryChange) chatStore.onRegistryChange();
    } else {
      chatShowCommandOutput(seat, "Done.");
    }
    conv.running = false;
    chatNotify();
  }

  function chatRunSlash(seat, text, depth) {
    var conv = chatConv(seat);
    var profile = chatSeatProfile(seat, conv);
    var body = String(text).replace(/^\//, "");
    var name = body.split(/\s+/)[0];
    var arg = body.slice(name.length).trim();
    var params = { session_id: conv.sessionId, command: "/" + body };
    if (profile) params.profile = profile;
    conv.running = true;
    chatNotify();
    function fail(err) {
      conv.running = false;
      chatAddMsg(seat, { role: "notice", kind: "error", text: "/" + name + " didn't run. " + chatPlainError(parseApiErrorMessage(err)) });
      chatNotify();
    }
    chatStore.client.request("slash.exec", params).then(function (res) {
      chatApplyDirective(seat, res, depth || 0);
    }, function (err) {
      if (err && err.code === 4018) {
        var dp = { name: name, arg: arg, session_id: conv.sessionId };
        if (profile) dp.profile = profile;
        chatStore.client.request("command.dispatch", dp).then(function (res) {
          chatApplyDirective(seat, res, depth || 0);
        }, fail);
        return;
      }
      fail(err);
    });
  }

  function chatSend(seat, text, isRetry) {
    var conv = chatConv(seat);
    if (conv.running || conv.creating) {
      chatAddMsg(seat, { role: "notice", text: chatSeatDisplay(seat) + " is still on the last message. Send again when it finishes." });
      chatNotify();
      return;
    }
    if (!chatStore.client || chatStore.conn !== "open") {
      // Never drop a message silently: keep it and say why it didn't go.
      if (!isRetry) chatAddMsg(seat, { role: "user", text: text });
      conv.failedSend = text;
      conv.failedOffline = true;
      conv.failedReason = "Waiting for Hermes. This sends on its own when the connection is back, or press Retry.";
      chatNotify();
      return;
    }
    conv.failedOffline = false;
    if (!isRetry) chatAddMsg(seat, { role: "user", text: text });
    var isSlash = /^\/[A-Za-z]/.test(text);
    var go = isSlash ? function () { chatRunSlash(seat, text, 0); } : function () { chatSubmit(seat, text); };
    if (!conv.sessionId) {
      conv.creating = true;
      chatNotify();
      chatLazyCreate(seat, function (err) {
        conv.creating = false;
        if (err) { chatCreateFailed(seat, text, err); return; }
        go();
      });
      return;
    }
    go();
  }

  function chatResumeSession(seat, sessionId) {
    var conv = chatConv(seat);
    if (conv.sessionId === sessionId && conv.messages.length) return;
    if (conv.creating) return;
    var profile = chatSeatProfile(seat, conv);
    var params = { session_id: sessionId };
    if (profile) params.profile = profile;
    conv.creating = true;
    chatNotify();
    chatStore.client.request("session.resume", params).then(function (res) {
      conv.creating = false;
      var oldSid = conv.sessionId;
      if (oldSid && oldSid !== res.session_id) {
        delete chatStore.sessionSeats[oldSid];
        chatStore.client.forgetSession(oldSid);
      }
      conv.sessionId = res.session_id;
      chatStore.sessionSeats[res.session_id] = seat;
      chatStore.client.noteSession(res.session_id, profile);
      var mapped = chatMapTranscript(res.messages || []).slice(-CHAT_HISTORY_RENDER);
      conv.messages = mapped;
      conv.loadedRowIds = {};
      (res.messages || []).forEach(function (m) {
        if (m && m.row_id != null) conv.loadedRowIds[m.row_id] = true;
      });
      conv.loadedCount = mapped.length;
      conv.totalCount = res.message_count || mapped.length;
      conv.hasMore = (res.message_count || 0) > CHAT_HISTORY_RENDER;
      conv.earlierLoaded = 0;
      conv.stream = null;
      conv.running = !!res.running;
      chatApplyInfo(conv, res.info);
      chatNotify();
    }, function () {
      conv.creating = false;
      conv.sessionId = null;
      conv.messages = [];
      chatAddMsg(seat, { role: "notice", text: "That chat couldn't be reopened — started a new one." });
      chatNotify();
    });
  }

  function chatLoadEarlier(seat) {
    var conv = chatConv(seat);
    if (!conv.sessionId || conv.loadingEarlier) return;
    var profile = chatSeatProfile(seat, conv);
    var offset = conv.earlierLoaded;
    var url = "/api/sessions/" + encodeURIComponent(conv.sessionId) + "/messages?order=oldest&limit=" + CHAT_HISTORY_PAGE + "&offset=" + offset;
    if (profile) url += "&profile=" + encodeURIComponent(profile);
    conv.loadingEarlier = true;
    chatNotify();
    fetchJSON(url).then(function (res) {
      conv.loadingEarlier = false;
      var rows = chatMapTranscript(res.messages || []);
      // Pages load oldest-first, so the middle of a long transcript fills
      // in as you keep loading; dedupe by row_id against rows already shown
      // (the REST page includes compression ancestors).
      var fresh = [];
      rows.forEach(function (m) {
        if (m.rowId == null || !conv.loadedRowIds[m.rowId]) {
          if (m.rowId != null) conv.loadedRowIds[m.rowId] = true;
          fresh.push(m);
        }
      });
      fresh.forEach(function (m) { m.id = "m" + (++chatMsgSeq); });
      conv.messages = fresh.concat(conv.messages);
      var returned = (res.pagination && res.pagination.returned) || rows.length;
      conv.earlierLoaded += returned;
      if (returned < CHAT_HISTORY_PAGE) conv.hasMore = false;
      chatNotify();
    }, function () {
      conv.loadingEarlier = false;
      chatNotify();
    });
  }

  function chatLoadRecents(seat, more) {
    var rec = chatStore.recents[seat] || { rows: [], offset: 0, total: 0, loading: false, loaded: false, profile: null };
    chatStore.recents[seat] = rec;
    if (rec.loading) return;
    var node = chatSeatNode(seat);
    var profile = node && node.profile;
    var limit = more ? CHAT_RECENT_PAGE : CHAT_RECENT_FIRST;
    var offset = more ? rec.offset : 0;
    var url = "/api/sessions?order=recent&limit=" + limit + "&offset=" + offset + "&archived=exclude";
    if (profile) url += "&profile=" + encodeURIComponent(profile);
    rec.loading = true;
    chatNotify();
    fetchJSON(url).then(function (res) {
      var rows = (res.sessions || []).map(function (s) {
        return { id: s.id, title: s.title || "Untitled chat", lastActive: s.last_active || null, count: s.message_count || 0 };
      });
      rec.rows = more ? rec.rows.concat(rows) : rows;
      rec.offset = offset + rows.length;
      rec.total = res.total || rec.rows.length;
      rec.loading = false;
      rec.loaded = true;
      rec.profile = profile || null;
      chatNotify();
    }, function () {
      rec.loading = false;
      chatNotify();
    });
  }

  // The roster loads after the panel mounts, so the first Recent fetch can
  // run before the seat's profile is known (and list the serving profile's
  // sessions instead). Refetch when the profile the list was fetched under
  // differs from the seat's profile now.
  function chatMaybeReloadRecents(seat) {
    var rec = chatStore.recents[seat];
    var node = chatSeatNode(seat);
    var prof = (node && node.profile) || null;
    if (!rec || !rec.loaded || rec.profile !== prof) chatLoadRecents(seat, false);
  }

  function chatUseFallback(seat) {
    var conv = chatConv(seat);
    conv.useFallback = true;
    var text = conv.failedSend;
    chatAddMsg(seat, { role: "notice", text: "Chatting with Hermes as your " + chatSeatDisplay(seat) + " instead." });
    // failedSend clears when the submit starts (chatSubmit); if the socket
    // is down the send returns early and the text stays queued for Retry.
    if (text) chatSend(seat, text, true);
    chatNotify();
  }

  // Overdue is a backend-derived flag on the task object (plugin_api
  // _is_overdue: non-terminal, due date before today). The frontend reads
  // it, never recomputes it — one source of truth.
  function Avatar(props) {
    var node = props.node;
    if (node.avatar_url) {
      return h("img", {
        className: "ceo-avatar-img" + (props.small ? " ceo-avatar-img-sm" : ""),
        src: node.avatar_url,
        alt: node.display_name || node.seat,
      });
    }
    return h("span", { className: "ceo-avatar-initials" + (props.small ? " ceo-avatar-initials-sm" : "") }, node.initials || "?");
  }

  function StatusBadge(props) {
    return h(Badge, { className: "ceo-status ceo-status-" + props.status },
      STATUS_LABEL[props.status] || props.status || "unknown");
  }

  function ErrorBox(props) {
    return h("div", { className: "ceo-error", role: "alert" },
      h("strong", null, "Could not load " + props.what + ". "),
      h("span", null, props.message),
      h(Button, { className: "ceo-retry", onClick: props.onRetry }, "Retry"));
  }

  function EmptyState(props) {
    return h("div", { className: "ceo-empty" }, props.children);
  }

  function TaskCard(props) {
    var t = props.task;
    return h("button", {
      type: "button",
      className: cn("ceo-task-card", props.selected && "ceo-task-card-selected", props.changed && "ceo-task-changed"),
      onClick: function () { props.onSelect(t.task_id); },
    },
      h("span", { className: "ceo-task-title" }, t.title || "(untitled task)"),
      h("span", { className: "ceo-task-meta" },
        h(StatusBadge, { status: t.status }),
        t.owner ? h("span", null, " · " + t.owner) : null,
        t.due_date ? h("span", null, " · due " + t.due_date) : null,
        t.overdue ? h(Badge, { className: "ceo-overdue" }, "Overdue") : null,
        t.approval_required ? h(Badge, { className: "ceo-type1" }, "Type 1") : null,
        t.kanban ? h(KanbanChip, { k: t.kanban }) : null),
      h("span", { className: "ceo-task-sub" },
        (t.seat || "unassigned seat") + " · updated " + timeOrUnknown(t.updated_at)));
  }

  // v0.7: the Hermes Kanban card a task runs as. Words, not codes.
  var KANBAN_WORDS = { created: "waiting", running: "working", blocked: "needs input", done: "done" };
  function KanbanChip(props) {
    var k = props.k || {};
    var word = KANBAN_WORDS[k.status] || k.status || "on the board";
    return h(Badge, {
      className: cn("ceo-kanban-chip", "ceo-kanban-" + (k.status || "created")),
      title: "Running on Hermes Kanban as card " + k.card + (k.board ? " (board " + k.board + ")" : "") +
        (k.assignee ? " · agent " + k.assignee : ""),
    }, "Kanban · " + word);
  }

  function TaskDetail(props) {
    var d = props.detail;
    if (!d) return null;
    var _as = useState(d.seat || "");
    var assignSeat = _as[0], setAssignSeat = _as[1];
    var status = d.task_status || d.status;
    var assignable = status === "proposed" || status === "approved";
    var completable = status === "running";
    var startable = status === "assigned" || status === "blocked" || status === "failed";
    return h(Card, { className: "ceo-detail" },
      h(CardHeader, null,
        h(CardTitle, null, d.title || "(untitled task)"),
        h(Button, { className: "ceo-close", onClick: props.onClose }, "Close")),
      h(CardContent, null,
        h("div", { className: "ceo-detail-grid" },
          h("div", null, h("strong", null, "Status: "), h(StatusBadge, { status: status })),
          h("div", null, h("strong", null, "Seat: "), d.seat || "unknown"),
          h("div", null, h("strong", null, "Owner: "), d.owner || "unassigned"),
          h("div", null, h("strong", null, "Route: "), d.model_route || "not routed"),
          h("div", null, h("strong", null, "Due: "), d.due_date || "none"),
          h("div", null, h("strong", null, "Created: "), timeOrUnknown(d.created_at)),
          h("div", null, h("strong", null, "Started: "), timeOrUnknown(d.started_at)),
          h("div", null, h("strong", null, "Completed: "), timeOrUnknown(d.completed_at)),
          h("div", null, h("strong", null, "Approved by: "), d.approved_by || "—"),
          h("div", null, h("strong", null, "Retries: "), String(d.retry_count == null ? 0 : d.retry_count)),
          d.kanban
            ? h("div", null, h("strong", null, "Hermes Kanban: "),
                "card " + d.kanban.card + (d.kanban.assignee ? " · " + d.kanban.assignee : "") + " · ",
                h(KanbanChip, { k: d.kanban }))
            : null),
        h("div", { className: "ceo-detail-desc" },
          h("strong", null, "Description: "),
          d.description || "none"),
        assignable
          ? h("div", { className: "ceo-detail-assign" },
              h("h4", null, "Assign"),
              h("select", {
                className: "ceo-select", value: assignSeat,
                onChange: function (e) { setAssignSeat(e.target.value); },
              },
                h("option", { value: "" }, "Pick a seat…"),
                (props.seats || []).map(function (s) {
                  return h("option", { key: s.seat, value: s.seat }, s.display_name || s.seat);
                })),
              h(Button, {
                disabled: !assignSeat || props.assignBusy,
                onClick: function () { props.onAssign(assignSeat); },
              }, props.assignBusy ? "Assigning…" : "Assign"))
          : null,
        startable
          ? h("div", { className: "ceo-detail-assign" },
              h("h4", null, "Start"),
              h(Button, {
                disabled: props.startBusy,
                onClick: function () { props.onStart(); },
              }, props.startBusy ? "Starting…" : (status === "assigned" ? "Start" : "Restart")),
              h("p", { className: "ceo-note" }, "Moves the task to running so it can be completed."))
          : null,
        completable
          ? h("div", { className: "ceo-detail-assign" },
              h("h4", null, "Finish"),
              h(Button, {
                disabled: props.completeBusy,
                onClick: function () { props.onComplete(); },
              }, props.completeBusy ? "Completing…" : "Mark complete"),
              h("p", { className: "ceo-note" }, "Completed, not verified — verification is a separate step."))
          : null,
        h("div", { className: "ceo-detail-exec" },
          h("h4", null, "Delegated execution"),
          (function () {
            var ex = d.execution;
            if (!ex) return h(EmptyState, null, "Not run yet — no delegated execution recorded for this task.");
            var route = ex.route || {};
            var toks = ex.tokens || {};
            return h("div", { className: "ceo-detail-grid" },
              h("div", null, h("strong", null, "Requested route: "), d.model_route || "not routed"),
              h("div", null, h("strong", null, "Ran on: "),
                route.refused ? "route refused"
                  : ((route.provider || route.model)
                      ? ((route.provider || "unknown provider") + " / " + (route.model || "unknown model"))
                      : "unknown")),
              h("div", null, h("strong", null, "Route label: "), route.label || "unknown"),
              h("div", null, h("strong", null, "Backend: "), route.backend || "unknown"),
              h("div", null, h("strong", null, "Reasoning effort: "), route.reasoning_effort || "unknown"),
              h("div", null, h("strong", null, "Service tier: "), route.service_tier || "unknown"),
              route.fallback_activated ? h("div", null, h(Badge, { className: "ceo-type1" }, "fallback provider took over")) : null,
              h("div", null, h("strong", null, "Tokens in / out: "),
                (toks.input == null ? "unknown" : String(toks.input)) + " / " + (toks.output == null ? "unknown" : String(toks.output))),
              h("div", null, h("strong", null, "Cost: "),
                ex.cost_usd == null ? "unknown"
                  : ("$" + ex.cost_usd + (ex.cost_status ? " (" + ex.cost_status + ")" : ""))),
              h("div", null, h("strong", null, "Duration: "), ex.duration_seconds == null ? "unknown" : (ex.duration_seconds + "s")),
              h("div", null, h("strong", null, "API calls: "), ex.api_calls == null ? "unknown" : String(ex.api_calls)),
              ex.exit_reason ? h("div", null, h("strong", null, "Exit: "), ex.exit_reason) : null,
              ex.failure_reason ? h("div", null, h("strong", null, "Failure: "), ex.failure_reason) : null,
              h("div", null, h("strong", null, "Recorded: "), timeOrUnknown(ex.recorded_at)));
          })()),
        h("div", { className: "ceo-detail-deps" },
          h("strong", null, "Dependencies: "),
          (d.dependencies && d.dependencies.length)
            ? d.dependencies.join(", ")
            : "none",
          d.dependencies_met === false ? h(Badge, { className: "ceo-type1" }, "blocked by dependency") : null),
        h("h4", null, "Execution history"),
        (d.history && d.history.length)
          ? h("ul", { className: "ceo-history" }, d.history.map(function (ev) {
              return h("li", { key: String(ev.id) },
                h("span", null, (ev.from_status || "—") + " → " + ev.to_status),
                h("span", { className: "ceo-history-meta" },
                  " · " + (ev.actor || "system") + " · " + timeOrUnknown(ev.at)),
                ev.note ? h("span", { className: "ceo-history-note" }, " — " + ev.note) : null);
            }))
          : h(EmptyState, null, "No recorded transitions yet — the task has not moved.")));
  }

  function CreateTaskForm(props) {
    var _t = useState("");
    var title = _t[0], setTitle = _t[1];
    var _s = useState("");
    var seat = _s[0], setSeat = _s[1];
    var _r = useState("");
    var runId = _r[0], setRunId = _r[1];
    var _a = useState(false);
    var type1 = _a[0], setType1 = _a[1];
    var _d = useState("");
    var dueDate = _d[0], setDueDate = _d[1];
    var _de = useState("");
    var description = _de[0], setDescription = _de[1];
    var runs = props.runs || [];
    // Run is optional: "" means the backend opens a new run for this task
    // (goal = the title). Picking a run only groups the task into it.
    var canSubmit = title.trim() && seat && !props.busy;
    function submit() {
      if (!canSubmit) return;
      // due_date / description are optional: undefined keys are dropped
      // by JSON.stringify, so the backend sees them only when given. A
      // bad due date is refused by the backend (400) and the parent shows
      // the server's detail string inline — never a silent failure.
      props.onCreate({
        run_id: runId || undefined, seat: seat,
        title: title.trim(), approval_required: type1,
        due_date: dueDate || undefined,
        description: description.trim() || undefined,
      }).then(function () {
        setTitle(""); setType1(false); setDueDate(""); setDescription("");
      }, function () { /* error shown by the parent */ });
    }
    return h("div", { className: "ceo-create-form" },
      h(Input, {
        className: "ceo-search", placeholder: "New task title…",
        value: title, onChange: function (e) { setTitle(e.target.value); },
      }),
      h("select", {
        className: "ceo-select", value: seat,
        onChange: function (e) { setSeat(e.target.value); },
      },
        h("option", { value: "" }, "Seat…"),
        (props.seats || []).map(function (s) {
          return h("option", { key: s.seat, value: s.seat }, s.display_name || s.seat);
        })),
      h("select", {
        className: "ceo-select", value: runId,
        title: "Optional. Leave on New run to start a fresh run for this task.",
        onChange: function (e) { setRunId(e.target.value); },
      },
        h("option", { value: "" }, "New run (automatic)"),
        runs.map(function (r) {
          return h("option", { key: r.run_id, value: r.run_id }, "Add to: " + (r.goal || r.run_id));
        })),
      h("label", { className: "ceo-type1-check" },
        h("input", {
          type: "checkbox", checked: type1,
          onChange: function (e) { setType1(e.target.checked); },
        }),
        " Type 1 (needs owner approval)"),
      h("input", {
        type: "date", className: "ceo-select", value: dueDate,
        title: "Due date (optional)",
        onChange: function (e) { setDueDate(e.target.value); },
      }),
      h("textarea", {
        className: "ceo-search", placeholder: "Description (optional)…",
        value: description, rows: 2,
        style: { flex: "1 1 100%" },
        onChange: function (e) { setDescription(e.target.value); },
      }),
      h(Button, { disabled: !canSubmit, onClick: submit },
        props.busy ? "Creating…" : "Create task"));
  }

  // Org chart: a compact tree with real reporting lines drawn in CSS
  // (.ceo-tree ul/li). Avatar is the seat's picture when the install config
  // gives one, otherwise initials.
  // v0.7: a seat's own name without the "(CFO)" the roster adds, since the
  // seat code is shown on its own line under it ("myFinance" / "CFO").
  function seatTitle(node) {
    var name = node.display_name || node.seat;
    var m = /^(.*) \(([^)]+)\)$/.exec(name);
    return m && m[2] === node.seat ? m[1] : name;
  }

  // v0.7: speak instead of typing. The browser turns speech into text in the
  // chat input; nothing is sent until the owner presses Send. Shown only
  // where the browser offers speech recognition.
  function MicButton(props) {
    var Rec = typeof window !== "undefined" ? (window.SpeechRecognition || window.webkitSpeechRecognition) : null;
    var _l = useState(false);
    var listening = _l[0], setListening = _l[1];
    var ref = useState(function () { return { current: null }; })[0];
    useEffect(function () {
      return function () { if (ref.current) { try { ref.current.abort(); } catch (e) { /* already stopped */ } } };
    }, []);
    if (!Rec) return null;
    function toggle() {
      if (ref.current) { try { ref.current.stop(); } catch (e) { /* already stopped */ } return; }
      var rec = new Rec();
      rec.interimResults = false;
      rec.continuous = false;
      rec.lang = (typeof navigator !== "undefined" && navigator.language) || "en-US";
      rec.onresult = function (e) {
        var said = "";
        for (var i = e.resultIndex; i < e.results.length; i++) said += e.results[i][0].transcript;
        if (said.trim()) props.onText(said.trim());
      };
      rec.onend = rec.onerror = function () { ref.current = null; setListening(false); };
      ref.current = rec;
      setListening(true);
      try { rec.start(); } catch (e) { ref.current = null; setListening(false); }
    }
    return h("button", {
      type: "button", className: cn("ceo-mic", listening && "ceo-mic-on"),
      title: listening ? "Listening… press to stop" : "Speak instead of typing (nothing sends until you press Send)",
      "aria-pressed": listening ? "true" : "false", onClick: toggle,
    }, h(Icon, { name: "mic" }));
  }

  // v0.7: "Needs your yes" beside the team. The exact action is shown in
  // full; an action too long to show in a line, or one recorded before
  // previews existed, is approved on the Approvals tab instead.
  var YES_ACTION_MAX = 160;
  // v0.7: the owner reads every action in plain words, never a tool name or
  // JSON. Every value still shows exactly as recorded, so nothing about what
  // gets approved is hidden by the wording.
  var ACTION_VERBS = ["update", "create", "add", "delete", "remove", "send", "pay", "post", "publish", "cancel",
    "change", "set", "issue", "refund", "transfer", "book", "buy", "order", "sign", "submit", "share", "email",
    "charge", "approve", "close", "open", "start", "stop", "run", "schedule", "invite", "upload", "move", "edit"];
  var HIDDEN_VALUE = "[redacted]";
  var COMMAND_TOOLS = ["terminal", "shell", "bash", "run command", "execute command", "execute code", "code execution",
    "run code", "python"];
  function plainWords(name) {
    return String(name || "").replace(/^mcp__[^_]+__/, "").replace(/[_\-.]+/g, " ").replace(/([a-z])([A-Z])/g, "$1 $2")
      .replace(/\s+/g, " ").trim().toLowerCase();
  }
  function actionVerbPhrase(tool) {
    var words = plainWords(tool).split(" ").filter(Boolean);
    if (!words.length) return "Do something";
    if (COMMAND_TOOLS.indexOf(words.join(" ")) !== -1) return "Run this on the computer";
    var lastVerb = ACTION_VERBS.indexOf(words[words.length - 1]) !== -1;
    var firstVerb = ACTION_VERBS.indexOf(words[0]) !== -1;
    var phrase;
    var MONEY_VERBS = ["pay", "charge", "refund", "transfer"];
    if (!firstVerb && lastVerb && words.length > 1) {
      var verb = words[words.length - 1], rest = words.slice(0, -1).join(" ");
      phrase = verb + (MONEY_VERBS.indexOf(verb) !== -1 ? " through " : " the ") + rest;
    }
    else if (firstVerb) phrase = words.join(" ");
    else phrase = "use " + words.join(" ");
    return phrase.charAt(0).toUpperCase() + phrase.slice(1);
  }
  function plainValue(v) {
    if (v === HIDDEN_VALUE) return "(hidden)";
    if (v === true) return "yes";
    if (v === false) return "no";
    if (v === null || v === undefined || v === "") return "(blank)";
    if (Array.isArray(v)) return v.map(plainValue).join(", ");
    if (typeof v === "object") {
      return Object.keys(v).map(function (k) { return plainWords(k) + " " + plainValue(v[k]); }).join(", ");
    }
    return String(v);
  }
  function plainAction(tool, args) {
    var keys = Object.keys(args || {});
    var head = actionVerbPhrase(tool);
    if (!keys.length) return head + ".";
    return head + ": " + keys.map(function (k) { return plainWords(k) + " " + plainValue(args[k]); }).join("; ") + ".";
  }
  // Chat shows what an agent is doing in plain words, not its tool names.
  var TOOL_WORDS = {
    ceo_brief: "writing a brief", ceo_assign: "handing work to a seat", ceo_decision_log: "noting a decision",
    ceo_route: "picking the right seat", ceo_orchestrate: "planning the work", ceo_choose_model: "choosing a model",
    ceo_tool_call: "checking an action", ceo_verify: "checking the work", ceo_closeout_checklist: "building a closeout checklist",
    q4_closeout_checklist: "building a year-end checklist", ceo_daily_check: "running the daily check",
    ceo_performance_check: "checking how the team is doing", ceo_status_check: "checking status", ceo_roster: "looking at the team",
    ceo_task_create: "making a task", ceo_task_status: "checking a task", ceo_task_list: "listing tasks",
    ceo_task_assign: "assigning a task", ceo_task_complete: "marking a task done", ceo_run_create: "starting a plan",
    ceo_run_status: "checking a plan", ceo_board_plan: "previewing the Kanban cards", ceo_board_start: "putting work on the Kanban board",
    kanban_create: "adding a Kanban card", web_search: "searching the web", web_extract: "reading a web page",
    read_file: "reading a file", write_file: "writing a file", search_files: "searching files", terminal: "running a command",
    vision_analyze: "looking at an image", delegate_task: "asking a helper", image_generate: "making an image",
  };
  function toolLabel(name, done) {
    var phrase = TOOL_WORDS[name] || ("using " + (plainWords(name) || "a tool"));
    phrase = phrase.charAt(0).toUpperCase() + phrase.slice(1);
    return done ? phrase : phrase + "…";
  }
  function hasHiddenValue(v) {
    if (v === HIDDEN_VALUE) return true;
    if (v && typeof v === "object") return Object.keys(v).some(function (k) { return hasHiddenValue(v[k]); });
    return false;
  }
  function parsedAction(t) {
    try { return t.action_preview ? JSON.parse(t.action_preview) : null; } catch (e) { return null; }
  }
  function yesAction(t) {
    if (!t.action_tool) return { text: null, full: true };
    var parsed = parsedAction(t);
    if (!parsed || parsed.truncated) return { text: actionVerbPhrase(t.action_tool) + " (details on the Approvals tab)", full: false };
    var text = plainAction(t.action_tool, parsed.arguments || {});
    return { text: text, full: text.length <= YES_ACTION_MAX };
  }

  // Swipe a card sideways (or press ×) to hide it from the Team tab. Hiding
  // approves and rejects nothing: the task stays waiting on the Approvals tab.
  var SWIPE_HIDE_PX = 90;
  function YesCard(props) {
    var t = props.task;
    var key = t.task_id;
    var act = yesAction(t);
    var busy = props.busy === "approve:" + key;
    var _dx = useState(0);
    var dx = _dx[0], setDx = _dx[1];
    var start = useState(function () { return { x: null, y: null, sideways: false }; })[0];
    function onTouchStart(e) {
      var p = e.touches && e.touches[0];
      if (!p) return;
      start.x = p.clientX; start.y = p.clientY; start.sideways = false;
    }
    function onTouchMove(e) {
      var p = e.touches && e.touches[0];
      if (!p || start.x === null) return;
      var mx = p.clientX - start.x, my = p.clientY - start.y;
      if (!start.sideways && Math.abs(mx) > 12 && Math.abs(mx) > Math.abs(my) * 1.5) start.sideways = true;
      if (start.sideways) setDx(mx);
    }
    function onTouchEnd() {
      var gone = start.sideways && Math.abs(dx) >= SWIPE_HIDE_PX;
      start.x = null; start.sideways = false;
      setDx(0);
      if (gone) props.onHide(key);
    }
    return h("div", {
      className: cn("ceo-yes-card", dx && "ceo-yes-card-swiping"),
      style: dx ? { transform: "translateX(" + dx + "px)", opacity: Math.max(0.3, 1 - Math.abs(dx) / 240) } : null,
      onTouchStart: onTouchStart, onTouchMove: onTouchMove, onTouchEnd: onTouchEnd, onTouchCancel: onTouchEnd,
    },
      h("div", { className: "ceo-yes-head" },
        h("span", { className: "ceo-yes-kicker" }, t.approval_required ? "Type 1 · needs you" : "Needs you"),
        h("span", { className: "ceo-yes-from" }, "from " + props.seatName),
        h("button", {
          type: "button", className: "ceo-yes-hide", onClick: function () { props.onHide(key); },
          title: "Hide from this tab (swipe works too). It still waits on the Approvals tab.", "aria-label": "Hide this approval card",
        }, "×")),
      h("div", { className: "ceo-yes-title", title: "Written by the agent; check the action below" }, t.title || "(untitled task)"),
      h(ActionSummary, { summary: t.action_summary }),
      act.text
        ? h("div", { className: "ceo-yes-action" },
            h("span", { className: "ceo-yes-action-label" }, "What you're approving"),
            h("span", { className: "ceo-yes-action-text" }, act.text))
        : h("p", { className: "ceo-note" }, "No exact action is named. Approving lets it be handed to a seat."),
      h("div", { className: "ceo-approval-actions" },
        act.full
          ? h(Button, {
              className: "ceo-approve", disabled: busy,
              onClick: function () { props.onApprove(key, t.confirm_code, t.action_preview); },
            }, busy ? "Approving…" : (t.action_tool ? "Approve exactly this" : "Approve"))
          : null,
        h(Button, { onClick: props.onOpen }, act.full ? "Details" : "Review the full action")));
  }

  function OrgNode(props) {
    var node = props.node;
    var selected = props.selectedSeat === node.seat;
    var live = isLive(node.last_activity);
    var changedSeats = props.changedSeats || {};
    var gaps = (node.missing || []).length;
    var name = seatTitle(node);
    return h("li", null,
      h("button", {
        type: "button",
        className: cn("ceo-org-node", selected && "ceo-org-node-selected", live && "ceo-org-node-live", changedSeats[node.seat] && "ceo-org-node-changed"),
        onClick: function () { props.onSelectSeat(selected ? null : node.seat); },
        title: name + " — " + node.seat + (node.bound ? " · agent: " + (node.profile || "linked") : " · no agent of its own yet") +
          (gaps ? " · " + gaps + " thing" + (gaps === 1 ? "" : "s") + " to set up: " + node.missing.join(", ") : "") +
          "\nClick to see its tasks and chat with it.",
      },
        h("span", { className: "ceo-org-avatar" },
          h(Avatar, { node: node, small: true }),
          live ? h("span", { className: "ceo-live-dot ceo-org-avatar-dot", "aria-label": "Active now" }) : null),
        h("span", { className: "ceo-org-text" },
          h("span", { className: "ceo-org-name" }, name),
          h("span", { className: "ceo-org-seat" }, node.seat),
          h("span", { className: "ceo-org-activity" }, live ? "Active now" : lastActiveText(node.last_activity))),
        gaps ? h("span", { className: "ceo-org-gaps", "aria-label": gaps + " things to set up" }, gaps) : null),
      !node.bound && props.onCreateAgent
        ? h("button", {
            type: "button", className: "ceo-linklike ceo-org-create",
            disabled: !!props.creatingSeat,
            onClick: function () { props.onCreateAgent(node.seat); },
            title: "Give this seat its own Hermes agent so it answers as itself",
          }, props.creatingSeat === node.seat ? "Linking…" : "Give it an agent")
        : null,
      node.children && node.children.length
        ? h("ul", null,
            node.children.map(function (child) {
              return h(OrgNode, {
                key: child.seat, node: child,
                onCreateAgent: props.onCreateAgent, creatingSeat: props.creatingSeat,
                selectedSeat: props.selectedSeat, onSelectSeat: props.onSelectSeat,
                changedSeats: changedSeats,
              });
            }))
        : null);
  }

  // Pending approval card: task + amber PENDING badge + Type 1 marker +
  // Approve / Reject / Assign. Assign uses the same route as the task
  // detail panel (owner = seat). Approval here is state, not an enforced
  // execution boundary — v0.5.0 is flag-only, stated in the UI note.
  // Stage 1 gate: the note under the buttons says whether approving this
  // task mints a one-time ticket for its recorded action, or is approval
  // only (no action recorded). Warn mode only — nothing is enforced yet.
  // Review #16: the owner approves the exact action, shown redacted, not
  // the agent-written title. Approve sends the action's confirm code.
  // A purchase, a payment or a financial record says so first, with what the
  // agent's request gives. What it leaves out reads "not given".
  function ActionSummary(props) {
    var s = props.summary;
    if (!s) return null;
    return h("div", { className: "ceo-action-summary" },
      h("h4", null, s.title),
      h("dl", null, s.rows.map(function (r) {
        return h("div", { key: r[0] }, h("dt", null, r[0]), h("dd", { className: r[1] === "not given" ? "ceo-note" : null }, r[1]));
      })),
      s.warn ? h("p", { className: "ceo-warn" }, s.warn) : null);
  }

  function ActionPreview(props) {
    var t = props.task;
    if (!t.action_tool) return null;
    var parsed = parsedAction(t);
    var args = parsed ? (parsed.arguments || {}) : null;
    return h("div", { className: "ceo-action-preview" },
      h(ActionSummary, { summary: t.action_summary }),
      h("p", { className: "ceo-note" }, h("strong", null, "You're approving exactly this:")),
      parsed
        ? h("p", { className: "ceo-action-words" }, plainAction(t.action_tool, args))
        : h("p", { className: "ceo-note" }, actionVerbPhrase(t.action_tool) + ". The details were saved before myCEO Pack could show them, so reject this and ask the agent again."),
      h("p", { className: "ceo-note" }, "The agent wrote the title above. Go by this line, not the title."),
      parsed && parsed.truncated
        ? h("p", { className: "ceo-warn" }, "Warning: part of this is too long to show. Only approve it if you trust where it came from.")
        : null,
      args && hasHiddenValue(args)
        ? h("p", { className: "ceo-note" }, "Anything that looks like a password, key or card number shows as (hidden).")
        : null,
      t.confirm_code && !props.blocking
        ? h("p", { className: "ceo-note" }, "Approving by typing or voice in chat? Say this code with it: " + t.confirm_code)
        : null);
  }

  // v0.7 goal intake: a drafted goal waits here until the owner confirms
  // the exact breakdown shown (the confirm code names this version).
  // Confirm creates the tasks; Type 2 ones are assigned to their seats.
  // Everything a confirm hands out is on the card in full: what each agent is
  // told, who it runs as and its order. Confirming assigns; it approves no action.
  function WorkerText(props) {
    return h("div", { className: "ceo-worker" },
      h("div", { className: props.fallback ? "ceo-note ceo-worker-fallback" : "ceo-note" }, props.note),
      h("div", { className: "ceo-note" }, props.label || "What the agent is told:"),
      h("pre", { className: "ceo-worker-text" }, props.text));
  }

  function GoalDraftCard(props) {
    var d = props.draft;
    var key = d.run_id;
    var items = d.items || [];
    var type1 = items.filter(function (it) { return it.approval_required; }).length;
    return h("div", { className: "ceo-approval-card" },
      h("div", { className: "ceo-task-meta" },
        h("span", { className: "ceo-pending-badge" }, "Goal draft"),
        type1 ? h(Badge, { className: "ceo-type1" }, type1 + " Type 1") : null),
      h("p", null, h("strong", null, d.goal || "(no goal text)")),
      h("p", { className: "ceo-note" }, "Drafted by the agent for " + (d.head_seat || "the head seat") +
        ". Nothing exists until you confirm. Check each task, not just the goal."),
      h("ol", { className: "ceo-history" }, items.map(function (it) {
        var bits = [];
        if (it.approval_required) bits.push("Type 1 · needs your yes after");
        if (it.due_date) bits.push("due " + it.due_date);
        if (it.depends_on && it.depends_on.length) bits.push("after " + it.depends_on.join(", "));
        return h("li", { key: String(it.item) },
          h("span", null, "[" + it.seat + "] " + it.title),
          bits.length ? h("span", { className: "ceo-history-meta" }, " · " + bits.join(" · ")) : null,
          h(WorkerText, { note: it.runs_as_note, fallback: it.runs_as_fallback, text: it.worker_instructions }));
      })),
      h("div", { className: "ceo-note" }, "Every card above also ends with:"),
      h("pre", { className: "ceo-worker-text" }, d.every_card_ends_with),
      d.brief_card
        ? h("div", null,
            h("p", null, "Last, after every card above: " + d.brief_card.title),
            h(WorkerText, { note: d.brief_card.runs_as_note, fallback: d.brief_card.runs_as_fallback,
              text: d.brief_card.worker_instructions }))
        : null,
      h("p", { className: "ceo-note" }, d.assignment_only),
      h("div", { className: "ceo-approval-actions" },
        h(Button, {
          className: "ceo-approve",
          disabled: !d.confirm_code || props.busy === "confirm:" + key,
          onClick: function () { props.onConfirm(key, d.confirm_code); },
        }, props.busy === "confirm:" + key ? "Confirming…" : "Confirm exactly these tasks"),
        h(Button, {
          className: "ceo-reject",
          disabled: props.busy === "discard:" + key,
          onClick: function () { props.onDiscard(key); },
        }, props.busy === "discard:" + key ? "Discarding…" : "Discard")));
  }

  function ApprovalRow(props) {
    var t = props.task;
    var _s = useState(t.seat || "");
    var assignSeat = _s[0], setAssignSeat = _s[1];
    var key = t.task_id;
    var assignable = t.status === "proposed" || t.status === "approved";
    var gateNote = t.action_tool
      ? props.blocking
        ? "If you approve with your passkey, the agent can do this once, in the next 10 minutes. Until then it's blocked."
        : "If you approve, the agent can do this once, in the next 30 minutes. For now myCEO Pack warns but doesn't block anything."
      : "This task doesn't name one exact action, so approving it records your OK and nothing more. " +
        (props.blocking ? "Each action it leads to still waits for its own approval." : "For now myCEO Pack warns but doesn't block anything.");
    return h("div", { className: "ceo-approval-card" },
      h("div", { className: "ceo-task-meta" },
        h("span", { className: "ceo-pending-badge" }, "Pending"),
        t.approval_required ? h(Badge, { className: "ceo-type1" }, "Type 1") : null),
      h(TaskCard, { task: t, selected: props.selected, onSelect: props.onSelect, changed: props.changed }),
      h(ActionPreview, { task: t, blocking: props.blocking }),
      h("div", { className: "ceo-approval-actions" },
        h(Button, {
          className: "ceo-approve",
          disabled: props.busy === "approve:" + key,
          onClick: function () { props.onApprove(key, t.confirm_code, t.action_preview); },
        }, props.busy === "approve:" + key ? "Approving…" : "Approve"),
        h(Button, {
          className: "ceo-reject",
          disabled: props.busy === "reject:" + key,
          onClick: function () { props.onReject(key); },
        }, props.busy === "reject:" + key ? "Rejecting…" : "Reject"),
        assignable
          ? h("span", { className: "ceo-detail-assign" },
              h("select", {
                className: "ceo-select", value: assignSeat,
                onChange: function (e) { setAssignSeat(e.target.value); },
              },
                h("option", { value: "" }, "Assign to…"),
                (props.seats || []).map(function (s) {
                  return h("option", { key: s.seat, value: s.seat }, s.display_name || s.seat);
                })),
              h(Button, {
                disabled: !assignSeat || props.busy === "assign:" + key,
                onClick: function () { props.onAssign(key, assignSeat); },
              }, props.busy === "assign:" + key ? "Assigning…" : "Assign"))
          : null),
      h("p", { className: "ceo-note" }, gateNote));
  }

  // Light markdown: code fences, inline `code`, **bold**, *italic*,
  // # headings shown bold, - bullets, and |tables|. No link rendering. Everything is built as React
  // elements, never as HTML, so reply text can't inject markup.
  function renderChatInline(line, keyBase) {
    var out = [];
    var re = /(\*\*[^*\n]+\*\*|`[^`\n]+`|(?:^|(?<=[\s(]))\*[^*\s][^*\n]*?\*(?=[\s.,;:!?)]|$)|(?:^|(?<=[\s(]))_[^_\s][^_\n]*?_(?=[\s.,;:!?)]|$))/g;
    var last = 0, m, n = 0;
    while ((m = re.exec(line)) !== null) {
      if (m.index > last) out.push(line.slice(last, m.index));
      var tok = m[0];
      if (tok.charAt(0) === "`") {
        out.push(h("code", { key: keyBase + "c" + (n++), className: "ceo-chat-inline-code" }, tok.slice(1, -1)));
      } else if (tok.slice(0, 2) === "**") {
        out.push(h("strong", { key: keyBase + "b" + (n++) }, tok.slice(2, -2)));
      } else {
        out.push(h("em", { key: keyBase + "i" + (n++) }, tok.slice(1, -1)));
      }
      last = m.index + tok.length;
    }
    if (last < line.length) out.push(line.slice(last));
    return out;
  }

  function chatTableCells(line) {
    var t = line.trim();
    if (t.charAt(0) === "|") t = t.slice(1);
    if (t.charAt(t.length - 1) === "|") t = t.slice(0, -1);
    return t.split("|").map(function (c) { return c.trim(); });
  }

  function renderChatTable(rows, keyBase) {
    // rows[1] is the |---|---| divider.
    var head = chatTableCells(rows[0]);
    var body = rows.slice(2).map(chatTableCells);
    return h("table", { key: keyBase, className: "ceo-chat-table" },
      h("thead", null, h("tr", null, head.map(function (c, i) {
        return h("th", { key: i }, renderChatInline(c, keyBase + "th" + i));
      }))),
      h("tbody", null, body.map(function (r, ri) {
        return h("tr", { key: ri }, r.map(function (c, ci) {
          return h("td", { key: ci }, renderChatInline(c, keyBase + "td" + ri + "_" + ci));
        }));
      })));
  }

  function renderChatProse(seg, keyBase) {
    var lines = seg.split("\n");
    var out = [];
    var j = 0;
    while (j < lines.length) {
      var line = lines[j];
      // A markdown table: a |row|, then a |---|---| divider.
      if (/^\s*\|.*\|\s*$/.test(line) && j + 1 < lines.length && /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$/.test(lines[j + 1])) {
        var rows = [line, lines[j + 1]];
        var k = j + 2;
        while (k < lines.length && /^\s*\|.*\|\s*$/.test(lines[k])) { rows.push(lines[k]); k++; }
        out.push(renderChatTable(rows, keyBase + "t" + j));
        j = k;
        continue;
      }
      if (j > 0) out.push("\n");
      var head = /^#{1,6}\s+(.*)$/.exec(line);
      var bullet = /^(\s*)[-*]\s+(.*)$/.exec(line);
      out.push(head
        ? h("strong", { key: keyBase + "h" + j }, renderChatInline(head[1], keyBase + "h" + j))
        : bullet
          ? h("span", { key: keyBase + "u" + j }, bullet[1] + "• ", renderChatInline(bullet[2], keyBase + "u" + j))
          : renderChatInline(line, keyBase + "l" + j));
      j++;
    }
    return out;
  }

  function renderChatText(text) {
    var parts = String(text || "").split(/```/);
    return parts.map(function (seg, i) {
      if (i % 2 === 1) {
        var code = seg.replace(/^[a-zA-Z0-9_-]+\n/, "").replace(/^\n/, "").replace(/\n$/, "");
        return h("pre", { key: i, className: "ceo-chat-code" }, code);
      }
      return h("div", { key: i, className: "ceo-chat-text" }, renderChatProse(seg, "s" + i));
    });
  }

  function renderChatMsg(m, seat) {
    if (m.role === "user") {
      return h("div", { key: m.id, className: "ceo-chat-msg ceo-chat-user" }, renderChatText(m.text));
    }
    if (m.role === "assistant") {
      return h("div", { key: m.id, className: "ceo-chat-msg ceo-chat-assistant" },
        m.text ? renderChatText(m.text) : h("span", { className: "ceo-chat-thinking" }, "…"));
    }
    if (m.role === "tool") {
      return h("div", { key: m.id, className: "ceo-chat-tool" },
        h("span", { className: "ceo-chat-tool-status" }, m.status === "done" ? "✓" : "…"),
        h("span", null, toolLabel(m.name, m.status === "done")),
        m.duration != null ? h("span", { className: "ceo-chat-tool-dur" }, m.duration + "s") : null);
    }
    return h("div", { key: m.id, className: "ceo-chat-notice" + (m.kind === "error" ? " ceo-chat-notice-error" : "") },
      h("span", null, m.text),
      m.link ? h("a", { href: m.link }, "Open in Sessions") : null,
      m.action === "fallback"
        ? h(Button, { onClick: function () { chatUseFallback(m.seat || seat); } },
            "Chat with Hermes as " + chatSeatDisplay(m.seat || seat) + " instead")
        : null,
      m.action === "native" && typeof SDK.openSeatChat === "function"
        ? h(Button, { onClick: function () { SDK.openSeatChat(m.profile); } },
            "Open a chat with " + chatSeatDisplay(m.seat || seat))
        : null);
  }

  function ChatBin(props) {
    var _v = useState(0);
    var bump = _v[1];
    var _in = useState("");
    var input = _in[0], setInput = _in[1];
    var _sr = useState(false);
    var showRecent = _sr[0], setShowRecent = _sr[1];
    var _ex = useState(false);
    var expanded = _ex[0], setExpanded = _ex[1];

    useEffect(function () {
      var fn = function () { bump(function (n) { return n + 1; }); };
      chatStore.listeners.push(fn);
      return function () {
        var i = chatStore.listeners.indexOf(fn);
        if (i !== -1) chatStore.listeners.splice(i, 1);
      };
    }, []);

    var seats = props.seats || [];
    chatStore.seats = seats;
    if (props.headSeat) chatStore.headSeat = props.headSeat;

    // One client for the tab's lifetime; the socket stays up while the
    // panel is collapsed (it hides, it doesn't unmount).
    useEffect(function () {
      if (chatStore.client) return undefined;
      if (!chatSdkOk()) {
        chatStore.conn = "failed";
        chatStore.banner = { text: "Chat here needs a newer Hermes. Update Hermes, then open this page again.", retry: false };
        chatNotify();
        return undefined;
      }
      var wireOpts = {
        WebSocketCtor: typeof WebSocket === "function" ? WebSocket : null,
        buildWsUrl: SDK.buildWsUrl,
        onEvent: chatOnEvent,
        onState: function (s, detail) {
          chatStore.conn = s;
          if (chatStore.reconnectTimer) { clearTimeout(chatStore.reconnectTimer); chatStore.reconnectTimer = null; }
          if (s === "failed" && !(detail && (detail.code === 4401 || detail.code === 4403 || detail.code === 4404))) {
            // The wire stops after its quick retries. Keep trying slowly so
            // the bar comes back by itself after an outage or a restart.
            chatStore.reconnectTimer = setTimeout(function () {
              chatStore.reconnectTimer = null;
              if (chatStore.client && chatStore.conn === "failed") chatStore.client.manualRetry();
            }, CHAT_RECONNECT_MS);
          }
          if (s === "open") {
            // Send anything that was typed while the connection was down.
            Object.keys(chatStore.convs).forEach(function (seatKey) {
              var c = chatStore.convs[seatKey];
              if (c && c.failedOffline && c.failedSend && !c.running && !c.creating) {
                setTimeout(function () { chatSend(seatKey, c.failedSend, true); }, 0);
              }
            });
          }
          if (s === "failed") {
            chatStore.banner = { text: (detail && detail.message) || "Couldn't reach the gateway — check it's running, then reopen chat.", retry: true };
          } else if (s === "retrying") {
            chatStore.banner = { text: "Connection dropped — retrying…", retry: false };
          } else {
            chatStore.banner = null;
          }
          chatNotify();
        },
        onReplayGap: function (sid) {
          var seat = sid && chatStore.sessionSeats[sid];
          if (seat) {
            var conv = chatConv(seat);
            if (conv.sessionId === sid) chatResumeSession(seat, sid);
          }
        },
      };
      chatStore.client = typeof SDK.createChatClient === "function"
        ? SDK.createChatClient(wireOpts)
        : createCeoChatWire(wireOpts);
      chatStore.client.connect();
      setInterval(chatAutoRetryTick, CHAT_RECONNECT_MS);
      // Network back or tab back in view: reconnect now instead of waiting,
      // and re-send anything that's waiting.
      var wake = function () {
        if (chatStore.client && chatStore.conn === "failed") chatStore.client.manualRetry();
        else setTimeout(chatAutoRetryTick, 500);
      };
      window.addEventListener("online", wake);
      document.addEventListener("visibilitychange", function () { if (!document.hidden) wake(); });
      return undefined;
    }, []);

    // Default seat: last-used, defaulting to the head seat (CEO).
    useEffect(function () {
      if (!chatStore.seat && seats.length) {
        chatStore.seat = chatStore.headSeat || "CEO";
        chatMaybeReloadRecents(chatStore.seat);
        chatNotify();
      }
    }, [seats.length, props.headSeat]);

    var seat = chatStore.seat || chatStore.headSeat || "CEO";
    var conv = chatConv(seat);
    var rec = chatStore.recents[seat] || { rows: [], offset: 0, total: 0, loading: false, loaded: false };

    useEffect(function () {
      chatMaybeReloadRecents(seat);
    }, [seat]);

    var msgCount = conv.messages.length;
    useEffect(function () {
      if (chatBodyEl && chatAtBottom) chatBodyEl.scrollTop = chatBodyEl.scrollHeight;
    }, [msgCount, seat, conv.running]);

    function switchSeat(next) {
      if (!next || next === chatStore.seat) return;
      chatStore.seat = next;
      var c = chatConv(next);
      if (c.sessionId && !c.messages.length && chatStore.conn === "open" && chatStore.client) {
        chatResumeSession(next, c.sessionId);
      }
      if (!chatStore.recents[next] || !chatStore.recents[next].loaded) chatLoadRecents(next, false);
      chatNotify();
    }

    var node = chatSeatNode(seat, seats);
    var displayName = (node && node.display_name) || seat;
    var bound = !!(node && node.bound);
    var conn = chatStore.conn;
    var connDot = conn === "open" ? "green" : (conn === "connecting" || conn === "retrying") ? "amber" : "grey";
    var connTitle = conn === "open" ? "Connected"
      : conn === "connecting" ? "Connecting…"
      : conn === "retrying" ? "Connection dropped — retrying…"
      : "Not connected";
    // Does this seat's agent have CEO Pack? The main agent (no profile, or
    // "default") is where this page itself runs, so yes. A seat profile is
    // checked by the server (GET /seats/install); a live session that
    // reports ceo_ tools is proof too. The live test showed "not installed"
    // for the main agent, because the session's tool map left plugin tools
    // out — so the tool map can say yes, but never no on its own.
    var seatProfile = node && node.profile;
    var installedMap = props.installed || {};
    var hasPack = conv.hasCeoPack === true ? true
      : (!seatProfile || seatProfile === "default") ? true
      : installedMap[seatProfile] === true ? true
      : installedMap[seatProfile] === false ? false
      : null;
    var ceoOn = props.ceoOn !== false;
    var gate = hasPack === true ? (ceoOn || props.blocking ? "on" : "paused") : hasPack === false ? "off" : null;
    var gateClass = gate === "on" ? "ceo-chat-gate-on" : gate === "off" ? "ceo-chat-gate-off" : "ceo-chat-gate-unknown";
    var gateWord = gate === "on" ? "on" : gate === "paused" ? "paused" : gate === "off" ? "off" : "?";
    var gateTitle = gate === "on"
      ? props.blocking
        ? "Safety check: on. This agent's risky actions are blocked until you approve them with your passkey."
        : "Safety check: on. myCEO Pack watches this agent's actions and flags risky ones (it warns, it doesn't block)."
      : gate === "paused"
        ? "Safety check: paused, because myCEO Pack is turned off for your whole team. Turn it on at the top right."
        : gate === "off"
          ? "Safety check: off. This agent doesn't have myCEO Pack yet. Use Get connected on the org chart."
          : "Safety check: checking…";
    var canSend = conn === "open" && !conv.running && !conv.creating;

    function doSend() {
      var text = input.trim();
      if (!text) return;
      setInput("");
      setExpanded(true);
      chatSend(seat, text);
    }

    // The bar follows the seat picked in the org chart: click a seat and
    // you're talking to it, with its recent chats one tap away.
    useEffect(function () {
      if (props.selectedSeat && props.selectedSeat !== chatStore.seat) switchSeat(props.selectedSeat);
    }, [props.selectedSeat]);

    function doStop() {
      if (!conv.sessionId || !chatStore.client) return;
      var params = { session_id: conv.sessionId };
      var profile = chatSeatProfile(seat, conv);
      if (profile) params.profile = profile;
      chatStore.client.request("session.interrupt", params).then(function () {
        conv.running = false;
        conv.stream = null;
        chatNotify();
      }, function () {
        conv.running = false;
        conv.stream = null;
        chatNotify();
      });
    }

    var placeholder = conn === "open"
      ? ("Talk to " + displayName + ", or just say what you need…")
      : (conn === "connecting" || conn === "retrying")
        ? "Connecting to Hermes… you can type now"
        : "Not connected to Hermes. Press Retry above";

    // Bottom strip, about 4:1. Collapsed it is one row: who you're talking
    // to, the connection dot, the Gate light, the input and Send.
    // Expanded, the seat's notes, recent chats and messages open above it.
    return h("div", {
      className: "ceo-chatbar" + (expanded ? " ceo-chatbar-open" : "") + (props.open ? "" : " ceo-chatbin-hidden") +
        (props.fade && !expanded && !conv.running && !conv.creating && !conv.failedSend && !chatStore.banner ? " ceo-chatbar-fade" : ""),
      role: "region", "aria-label": "Chat with " + displayName,
    },
      expanded
        ? h("div", { className: "ceo-chatbar-panel" },
            h("div", { className: "ceo-chat-sub" },
              h("span", { className: "ceo-chat-model" }, "Model: " + (conv.model || "unknown")),
              conv.title ? h("span", { className: "ceo-chat-title" }, conv.title) : null),
            !bound
              ? h("p", { className: "ceo-note" },
                  displayName + " doesn't have its own agent yet, so your main Hermes agent is answering for it. ",
                  "To give it one, open the org chart and press Get connected, or type /ceo setup here.")
              : null,
            bound && gate === "off"
              ? h("p", { className: "ceo-note" },
                  displayName + "'s agent doesn't have myCEO Pack yet, so it can chat but can't take tasks or use /ceo. ",
                  "Press Get connected on the org chart to add it.")
              : null,
            h("div", { className: "ceo-chat-recent" },
              h("button", {
                type: "button",
                className: "ceo-chat-recent-toggle",
                onClick: function () { setShowRecent(!showRecent); },
              },
                "Recent chats (" + rec.rows.length + ")" +
                (rec.total > rec.rows.length ? " of " + rec.total : "") +
                (showRecent ? " ▾" : " ▸")),
              showRecent
                ? h("div", null,
                    rec.rows.length
                      ? rec.rows.map(function (r) {
                          return h("button", {
                            type: "button",
                            key: r.id,
                            className: "ceo-chat-recent-row" + (conv.sessionId === r.id ? " ceo-chat-recent-active" : ""),
                            onClick: function () { chatResumeSession(seat, r.id); },
                          },
                            h("span", { className: "ceo-chat-recent-title" }, r.title),
                            h("span", { className: "ceo-chat-recent-meta" },
                              (r.count ? r.count + " messages · " : "") + timeOrUnknown(r.lastActive ? new Date(r.lastActive * 1000).toISOString() : null)));
                        })
                      : h("p", { className: "ceo-note" }, "No recent chats for this seat yet."),
                    rec.rows.length < rec.total
                      ? h(Button, {
                          disabled: rec.loading,
                          onClick: function () { chatLoadRecents(seat, true); },
                        }, rec.loading ? "Loading…" : "Show more")
                      : null)
                : null),
            h("div", {
              className: "ceo-chat-body",
              ref: function (el) { chatBodyEl = el; },
              onScroll: function (e) {
                var el = e.target;
                chatAtBottom = (el.scrollHeight - el.scrollTop - el.clientHeight) < 40;
              },
            },
              conv.hasMore
                ? h("div", { className: "ceo-chat-more" },
                    h(Button, {
                      disabled: conv.loadingEarlier,
                      onClick: function () { chatLoadEarlier(seat); },
                    }, conv.loadingEarlier ? "Loading…" : "Load earlier messages"))
                : null,
              conv.messages.length === 0 && !conv.sessionId && !conv.creating
                ? h("div", { className: "ceo-chat-empty" },
                    h("div", null, h("strong", null, displayName), " — " + seat),
                    h("p", { className: "ceo-note" }, "No chats with " + displayName + " yet."))
                : conv.messages.map(function (m) { return renderChatMsg(m, seat); }),
              conv.creating
                ? h("div", { className: "ceo-chat-notice" }, "Starting chat…")
                : null))
        : null,
      chatStore.banner
        ? h("div", { className: "ceo-chat-banner", role: "alert" },
            h("span", null, chatStore.banner.text),
            chatStore.banner.retry
              ? h(Button, {
                  className: "ceo-retry",
                  onClick: function () { if (chatStore.client) chatStore.client.manualRetry(); },
                }, "Retry")
              : null)
        : null,
      conv.failedSend
        ? h("div", { className: "ceo-chat-banner", role: "alert" },
            h("span", null, conv.failedReason || "Message not sent."),
            conv.autoRetry > 0 && conv.autoRetry <= CHAT_AUTO_RETRY_MAX
              ? h("span", { className: "ceo-note" }, " Trying again on its own…")
              : null,
            h(Button, {
              className: "ceo-retry",
              onClick: function () {
                var text = conv.failedSend;
                if (text) { conv.autoRetry = 0; chatSend(seat, text, true); }
              },
            }, "Retry"))
        : null,
      h("div", { className: "ceo-chatbar-row" },
        h("select", {
          className: "ceo-select ceo-chat-seat", value: seat,
          onChange: function (e) { switchSeat(e.target.value); },
          title: "Which seat you're chatting with",
        },
          seats.length
            ? seats.map(function (s) {
                return h("option", { key: s.seat, value: s.seat }, s.display_name || s.seat);
              })
            : h("option", { value: seat }, seat)),
        h("span", { className: "ceo-chat-dot ceo-chat-dot-" + connDot, title: connTitle }),
        h("span", { className: "ceo-chat-gate " + gateClass, title: gateTitle }, "Safety: " + gateWord),
        h("textarea", {
          className: "ceo-chat-input",
          rows: 1,
          value: input,
          placeholder: placeholder,
          onChange: function (e) { setInput(e.target.value); },
          onKeyDown: function (e) {
            if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); doSend(); }
          },
        }),
        h(MicButton, { onText: function (said) { setInput(function (prev) { return prev && prev.trim() ? prev.replace(/\s*$/, " ") + said : said; }); } }),
        conv.running
          ? h(Button, { onClick: doStop }, "Stop")
          : h(Button, { disabled: conv.creating || !input.trim(), onClick: doSend }, conv.creating ? "Opening…" : "Send"),
        h(Button, {
          className: "ceo-chatbar-toggle",
          onClick: function () { setExpanded(!expanded); },
          title: expanded ? "Hide history" : "Show history and recent chats",
          "aria-expanded": expanded ? "true" : "false",
        }, expanded ? "▾" : "▴"),
        h(Button, { className: "ceo-close", onClick: props.onClose, title: "Hide chat" }, "×")));
  }

  // "Get connected": in one-profile-per-seat mode each seat's own agent
  // needs CEO Pack too. Folded behind one red button until the owner opens
  // it. CEO Pack never installs itself into another profile or writes its
  // config: the card shows Hermes' own commands (install at the exact
  // version this copy runs, enable, turn on slash-command replies) for the
  // owner to run in a terminal, where Hermes' safety check asks them first.
  // While the card is open it re-checks every few seconds (GET
  // /seats/install, read-only) and ticks each agent off as it comes online.
  //
  // Dots: red open ring = not connected, yellow spinning ring = checking,
  // green solid glow = connected.
  function TeamConnect(props) {
    var st = props.install;
    var _open = useState(false);
    var open = _open[0], setOpen = _open[1];
    var _os = useState(/win/i.test((navigator.platform || "") + (navigator.userAgent || "")) ? "powershell" : "bash");
    var os = _os[0], setOs = _os[1];
    var _chk = useState(false);
    var checking = _chk[0], setChecking = _chk[1];
    var _cp = useState(false);
    var copied = _cp[0], setCopied = _cp[1];
    var profiles = (st && st.profiles) || [];
    var installed = (st && st.installed) || {};
    var ready = profiles.filter(function (p) { return installed[p] === true; });
    var allReady = profiles.length > 0 && ready.length === profiles.length;
    // v0.7: seats running an older CEO Pack than this copy.
    var outdated = (st && st.outdated) || [];
    var versions = (st && st.versions) || {};
    function recheck() {
      setChecking(true);
      Promise.resolve(props.onRecheck && props.onRecheck()).then(
        function () { setChecking(false); }, function () { setChecking(false); });
    }
    useEffect(function () {
      if (!open || allReady || !props.onRecheck) return undefined;
      var t = setInterval(function () { props.onRecheck(); }, 5000);
      return function () { clearInterval(t); };
    }, [open, allReady]);
    if (!st || !profiles.length) return null;
    function nodeFor(p) {
      var list = props.seats || [];
      for (var i = 0; i < list.length; i++) if (list[i].profile === p) return list[i];
      return { seat: p, initials: p.slice(0, 2).toUpperCase() };
    }
    var left = profiles.length - ready.length;

    if (!open) {
      return h("div", { className: "ceo-team-bar" },
        allReady
          ? h("button", { type: "button", className: "ceo-team-pill-ok", onClick: function () { setOpen(true); }, title: "See your team's connections" },
              h("span", { className: "ceo-dot " + (outdated.length ? "ceo-dot-update" : "ceo-dot-ok") }),
              outdated.length ? "Team connected · " + outdated.length + " to update" : "Team connected")
          : h("button", { type: "button", className: "ceo-team-cta", onClick: function () { setOpen(true); } },
              "Get connected · Prepare your team",
              h("span", { className: "ceo-team-cta-count" }, left + " to go")));
    }

    var cmds = st.commands || {};
    var text = cmds[os] || "";
    var replies = cmds[os + "_replies"] || "";
    function copyReplies() {
      try { if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(replies); } catch (e) { /* ignore */ }
    }
    function copy() {
      var done = function () { setCopied(true); setTimeout(function () { setCopied(false); }, 1600); };
      try {
        if (navigator.clipboard && navigator.clipboard.writeText) { navigator.clipboard.writeText(text).then(done, function () {}); return; }
      } catch (e) { /* fall through */ }
    }
    return h("div", { className: "ceo-team-card", role: "region", "aria-label": "Connect your team" },
      h("div", { className: "ceo-team-head" },
        h("strong", null, allReady ? "Your team is connected" : "Connect your team"),
        h("span", { className: "ceo-note" },
          allReady
            ? "Every agent can take tasks, report back here, and check with you before anything risky."
            : "Each agent needs myCEO Pack to take tasks, report back here, and check with you before anything risky. " +
              "Run Hermes' own commands below in a terminal on this computer. Hermes checks myCEO Pack and asks you before it adds it. " +
              "We'll tick each agent off here as it comes online."),
        h("button", { type: "button", className: "ceo-icon-btn ceo-team-close", title: "Close", "aria-label": "Close", onClick: function () { setOpen(false); } }, "×")),
      h("div", { className: "ceo-team-pills" },
        profiles.map(function (p) {
          var ok = installed[p] === true;
          var old = ok && outdated.indexOf(p) >= 0;
          var dot = old ? "update" : ok ? "ok" : checking ? "busy" : "off";
          var word = old ? "Connected · v" + versions[p] + ", update available"
            : ok ? "Connected" + (versions[p] ? " · v" + versions[p] : "") : checking ? "Checking…" : "Not connected yet";
          var node = nodeFor(p);
          return h("span", {
            key: p, className: "ceo-team-pill",
            title: (node.display_name ? node.display_name + " (" + node.seat + ") · " : "") + p + " — " + word,
          },
            h(Avatar, { node: node, small: true }),
            h("span", { className: "ceo-team-pill-name" }, node.display_name || p),
            h("span", { className: "ceo-dot ceo-dot-" + dot, "aria-label": word }));
        })),
      !allReady && text
        ? h("div", { className: "ceo-team-diy" },
            h("div", { className: "ceo-team-os", role: "tablist", "aria-label": "Your terminal" },
              h("button", { type: "button", role: "tab", "aria-selected": os === "powershell" ? "true" : "false",
                className: cn("ceo-linklike", os === "powershell" && "ceo-team-os-on"), onClick: function () { setOs("powershell"); } }, "Windows (PowerShell)"),
              h("button", { type: "button", role: "tab", "aria-selected": os === "bash" ? "true" : "false",
                className: cn("ceo-linklike", os === "bash" && "ceo-team-os-on"), onClick: function () { setOs("bash"); } }, "Mac / Linux")),
            h("pre", { className: "ceo-chat-code ceo-install-cmd" }, text),
            h("p", { className: "ceo-note" },
              "For each agent this installs myCEO Pack at the same version you run and switches it on. " +
              "Then restart that agent's gateway, or Hermes Desktop, so it loads."),
            replies
              ? h("details", { className: "ceo-team-optional" },
                  h("summary", null, "Optional: let each agent answer in chat on its own"),
                  h("p", { className: "ceo-note" },
                    "This lets myCEO Pack start an agent's reply in chat when you ask it for something, and add notes to that chat. " +
                    "Leave it off if you'd rather send the next message yourself. Copy the line below into a terminal on that computer."),
                  h("pre", { className: "ceo-chat-code ceo-install-cmd" }, replies),
                  h("button", { type: "button", className: "ceo-btn", onClick: copyReplies }, "Copy this line"))
              : null)
        : null,
      allReady && outdated.length && st.update_commands
        ? h("div", { className: "ceo-team-diy" },
            h("p", { className: "ceo-note" },
              outdated.length + (outdated.length === 1 ? " agent runs" : " agents run") + " an older myCEO Pack" +
              (st.current_version ? " than yours (v" + st.current_version + ")" : "") +
              ". Run Hermes' own update below, then restart that agent's gateway."),
            h("pre", { className: "ceo-chat-code ceo-install-cmd" }, st.update_commands[os] || ""),
            h("button", { type: "button", className: "ceo-btn", onClick: function () {
              try { navigator.clipboard.writeText(st.update_commands[os] || ""); } catch (e) { /* ignore */ }
            } }, "Copy update"))
        : null,
      props.error ? h("p", { className: "ceo-note ceo-setup-errors" }, props.error) : null,
      h("div", { className: "ceo-team-actions" },
        h("span"),
        h("span", { className: "ceo-team-buttons" },
          h("button", { type: "button", className: "ceo-btn", onClick: function () { setOpen(false); } }, allReady ? "Close" : "Not now"),
          !allReady && text
            ? h("button", { type: "button", className: "ceo-btn", onClick: copy }, copied ? "Copied" : "Copy commands")
            : null,
          !allReady
            ? h("button", { type: "button", className: "ceo-btn ceo-btn-primary", disabled: checking, onClick: recheck },
                checking ? "Checking…" : "Check again")
            : null)));
  }

  // "Give it an agent" for one seat. Linking an agent the owner already has
  // comes first. Creating a new Hermes profile is a separate, explicit
  // choice, and it copies nothing unless the owner ticks "copy my API keys"
  // (never logins: providers with single-use refresh tokens would sign the
  // main profile out).
  function SeatAgentCard(props) {
    var _k = useState(false);
    var shareKeys = _k[0], setShareKeys = _k[1];
    var seat = props.seat;
    var slug = seat === "Chief of Staff" ? "chief-of-staff" : String(seat || "").toLowerCase();
    var busy = !!props.busy;
    return h("div", { className: "ceo-team-card", role: "region", "aria-label": "Give " + seat + " its own agent" },
      h("div", { className: "ceo-team-head" },
        h("strong", null, "Give " + seat + " its own agent"),
        h("span", { className: "ceo-note" },
          "First we look for an agent you already have. If there isn't one, you can make a new Hermes profile just for this seat."),
        h("button", { type: "button", className: "ceo-icon-btn ceo-team-close", title: "Close", "aria-label": "Close", onClick: props.onClose }, "×")),
      props.message ? h("p", { className: "ceo-note" }, props.message) : null,
      props.error ? h("p", { className: "ceo-note ceo-setup-errors" }, props.error) : null,
      props.done
        ? h("div", { className: "ceo-team-actions" }, h("span"),
            h("span", { className: "ceo-team-buttons" },
              h("button", { type: "button", className: "ceo-btn ceo-btn-primary", onClick: props.onClose }, "Done")))
        : null,
      props.done ? null : h("label", { className: "ceo-team-check" },
        h("input", { type: "checkbox", checked: shareKeys, disabled: busy, onChange: function (e) { setShareKeys(!!e.target.checked); } }),
        h("span", null, "If I create one, copy my API keys and model into it. ",
          h("strong", null, "Never my logins."))),
      props.done ? null : h("p", { className: "ceo-note" }, shareKeys
        ? "Hermes copies your API keys and model from your main profile. Your logins stay with your main agent; the new one reads them in place."
        : "Nothing is copied. Give the new agent a model in Hermes before you chat with it."),
      props.done ? null : h("div", { className: "ceo-team-actions" },
        h("span"),
        h("span", { className: "ceo-team-buttons" },
          h("button", { type: "button", className: "ceo-btn", disabled: busy, onClick: props.onClose }, "Not now"),
          h("button", { type: "button", className: "ceo-btn", disabled: busy, onClick: props.onLink }, "Link my existing agent"),
          h("button", { type: "button", className: "ceo-btn ceo-btn-primary", disabled: busy,
            onClick: function () { props.onCreate(shareKeys); } }, busy ? "Working…" : "Create " + slug))));
  }

  // Small popover anchored under a toolbar button. Click outside or Esc
  // closes it.
  function Popover(props) {
    useEffect(function () {
      if (!props.open) return undefined;
      function onKey(e) { if (e.key === "Escape") props.onClose(); }
      document.addEventListener("keydown", onKey);
      return function () { document.removeEventListener("keydown", onKey); };
    }, [props.open]);
    if (!props.open) return null;
    return h("div", null,
      h("div", { className: "ceo-pop-scrim", onClick: props.onClose }),
      h("div", { className: "ceo-pop", role: "dialog", "aria-label": props.label }, props.children));
  }

  var CHAT_FADE_KEY = "ceo-pack.chat-fade";
  function readPref(key, dflt) {
    try { var v = window.localStorage.getItem(key); return v === null ? dflt : v === "1"; } catch (_e) { return dflt; }
  }
  function writePref(key, v) {
    try { window.localStorage.setItem(key, v ? "1" : "0"); } catch (_e) {}
  }
  var HIDDEN_YES_KEY = "ceo-pack.hidden-approvals";
  function readHiddenYes() {
    try { var v = JSON.parse(window.localStorage.getItem(HIDDEN_YES_KEY) || "[]"); return Array.isArray(v) ? v : []; } catch (_e) { return []; }
  }
  function writeHiddenYes(ids) {
    try { window.localStorage.setItem(HIDDEN_YES_KEY, JSON.stringify(ids.slice(-50))); } catch (_e) {}
  }
  // On a phone the chat bar starts folded away (the chat button opens it),
  // so it doesn't sit over the cards.
  function isNarrowScreen() {
    try { return !!(window.matchMedia && window.matchMedia("(max-width: 760px)").matches); } catch (_e) { return false; }
  }

  // Toolbar icons: plain inline SVG, drawn in the current text color.
  function Icon(props) {
    var paths = {
      gear: "M12 15.5a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7Zm7.4-2.5a7.6 7.6 0 0 0 0-2l2-1.6-2-3.4-2.4 1a7.4 7.4 0 0 0-1.7-1L15 3.5h-4l-.4 2.5a7.4 7.4 0 0 0-1.7 1l-2.4-1-2 3.4 2 1.6a7.6 7.6 0 0 0 0 2l-2 1.6 2 3.4 2.4-1c.5.4 1.1.7 1.7 1l.4 2.5h4l.4-2.5c.6-.3 1.2-.6 1.7-1l2.4 1 2-3.4-2-1.6Z",
      globe: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18Zm0 0c2.5-2.4 3.8-5.4 3.8-9S14.5 5.4 12 3m0 18c-2.5-2.4-3.8-5.4-3.8-9S9.5 5.4 12 3M3.5 9h17M3.5 15h17",
      refresh: "M20 11a8 8 0 1 0-2.3 5.7M20 4v7h-7",
      chat: "M4 5h16v11H9l-5 4V5Z",
      mic: "M12 3a3 3 0 0 0-3 3v5a3 3 0 0 0 6 0V6a3 3 0 0 0-3-3Zm-7 8a7 7 0 0 0 14 0M12 18v3",
    };
    return h("svg", { viewBox: "0 0 24 24", width: 15, height: 15, fill: "none", stroke: "currentColor", strokeWidth: 1.8, strokeLinecap: "round", strokeLinejoin: "round", "aria-hidden": "true" },
      h("path", { d: paths[props.name] }));
  }

  function CEOPackPage() {
    var _s = useState(null);
    var data = _s[0], setData = _s[1];
    var _e = useState({});
    var errors = _e[0], setErrors = _e[1];
    var _l = useState(true);
    var loading = _l[0], setLoading = _l[1];
    // The gate's chat note links straight to the approvals (#approvals).
    var _t = useState(window.location && window.location.hash === "#approvals" ? "approvals" : "org");
    var tab = _t[0], setTab = _t[1];
    var _ss = useState(null);
    var selectedSeat = _ss[0], setSelectedSeat = _ss[1];
    var _sset = useState({ current: null, errors: [], needs: [] });
    var seatSetup = _sset[0], setSeatSetup = _sset[1];
    var _ac = useState(null);
    var agentCard = _ac[0], setAgentCard = _ac[1];
    var _st = useState(null);
    var selectedTaskId = _st[0], setSelectedTaskId = _st[1];
    var _sd = useState(null);
    var selectedTask = _sd[0], setSelectedTask = _sd[1];
    var _f = useState("");
    var filterText = _f[0], setFilterText = _f[1];
    var _fs = useState("all");
    var filterStatus = _fs[0], setFilterStatus = _fs[1];
    var _ch = useState({ tasks: {}, seats: {}, history: {}, at: 0 });
    var changed = _ch[0], setChanged = _ch[1];
    var _wb = useState(null);
    var writeBusy = _wb[0], setWriteBusy = _wb[1];
    var _we = useState(null);
    var writeError = _we[0], setWriteError = _we[1];
    var _co = useState(function () { return !isNarrowScreen(); });
    var chatOpen = _co[0], setChatOpen = _co[1];
    var _in = useState(null);
    var install = _in[0], setInstall = _in[1];
    var _ie = useState(null);
    var installErr = _ie[0], setInstallErr = _ie[1];
    var _so = useState(false);
    var settingsOpen = _so[0], setSettingsOpen = _so[1];
    var _bo = useState(false);
    var browserOpen = _bo[0], setBrowserOpen = _bo[1];
    var _bu = useState("");
    var browserUrl = _bu[0], setBrowserUrl = _bu[1];
    var _cf = useState(readPref(CHAT_FADE_KEY, true));
    var _hy = useState(readHiddenYes);
    var hiddenYes = _hy[0], setHiddenYes = _hy[1];
    var _cr = useState(false);
    var createOpen = _cr[0], setCreateOpen = _cr[1];
    var chatFade = _cf[0], setChatFade = _cf[1];

    // Which seat agents have CEO Pack, and how a running setup is going.
    var loadInstall = useCallback(function () {
      return fetchJSON(API + "/seats/install").then(function (v) { setInstall(v); return v; },
        function (e) { setInstallErr(parseApiErrorMessage(e)); });
    }, []);

    var load = useCallback(function () {
      setLoading(true);
      var jobs = {
        summary: fetchJSON(API + "/summary"),
        roster: fetchJSON(API + "/roster"),
        tasks: fetchJSON(API + "/tasks?limit=200"),
        activity: fetchJSON(API + "/activity"),
        brief: fetchJSON(API + "/brief/daily"),
        passkeys: fetchJSON(API + "/passkeys"),
        gateSettings: fetchJSON(API + "/gate/settings"),
        approvals: fetchJSON(API + "/approvals"),
        runs: fetchJSON(API + "/runs?limit=20"),
        org: fetchJSON(API + "/org"),
      };
      var keys = Object.keys(jobs);
      Promise.all(keys.map(function (k) {
        return jobs[k].then(
          function (v) { return { k: k, ok: true, v: v }; },
          function (err) { return { k: k, ok: false, err: parseApiErrorMessage(err) }; });
      })).then(function (results) {
        var next = {};
        var nextErrors = {};
        results.forEach(function (r) {
          if (r.ok) next[r.k] = r.v; else nextErrors[r.k] = r.err;
        });
        // Live window: diff this poll against what we last saw, so
        // just-changed rows flash once. The first load only primes the
        // snapshot — everything is "new" then, and flashing it all would
        // be noise.
        var fresh = { tasks: {}, seats: {}, history: {} };
        if (lastSeenPrimed) {
          (next.tasks && next.tasks.tasks || []).forEach(function (t) {
            var prev = lastSeen.tasks[t.task_id];
            if (!prev || prev.status !== t.status || prev.updated_at !== t.updated_at) fresh.tasks[t.task_id] = true;
          });
          (next.roster && next.roster.seats || []).forEach(function (s) {
            if (lastSeen.seats[s.seat] !== s.last_activity) fresh.seats[s.seat] = true;
          });
          (next.activity && next.activity.recent_history || []).forEach(function (ev) {
            if (!lastSeen.history[ev.id]) fresh.history[ev.id] = true;
          });
        }
        var seenTasks = {};
        (next.tasks && next.tasks.tasks || []).forEach(function (t) {
          seenTasks[t.task_id] = { status: t.status, updated_at: t.updated_at };
        });
        var seenSeats = {};
        (next.roster && next.roster.seats || []).forEach(function (s) {
          seenSeats[s.seat] = s.last_activity;
        });
        var seenHistory = {};
        (next.activity && next.activity.recent_history || []).forEach(function (ev) {
          seenHistory[ev.id] = true;
        });
        lastSeen = { tasks: seenTasks, seats: seenSeats, history: seenHistory };
        lastSeenPrimed = true;
        var stamp = Date.now();
        setChanged({ tasks: fresh.tasks, seats: fresh.seats, history: fresh.history, at: stamp });
        setTimeout(function () {
          setChanged(function (cur) {
            return cur.at === stamp ? { tasks: {}, seats: {}, history: {}, at: 0 } : cur;
          });
        }, 5000);
        setData(function (prev) { return Object.assign({}, prev || {}, next); });
        setErrors(nextErrors);
        setLoading(false);
        if (next.org && next.org.mode === "seats") loadInstall();
      });
    }, []);

    useEffect(function () {
      load();
      var timer = setInterval(load, 30000);
      // A chat turn writes to the registry; refresh now so the board and
      // the seat's Live dot update with the message, not 30 s later.
      chatStore.onRegistryChange = load;
      return function () {
        clearInterval(timer);
        if (chatStore.onRegistryChange === load) chatStore.onRegistryChange = null;
      };
    }, [load]);

    useEffect(function () {
      if (!selectedTaskId) { setSelectedTask(null); return; }
      fetchJSON(API + "/tasks/" + encodeURIComponent(selectedTaskId)).then(
        function (v) { setSelectedTask(v); },
        function (err) { setSelectedTask({ _error: parseApiErrorMessage(err) }); });
    }, [selectedTaskId]);

    // A tapped task's details open above the list; bring them into view.
    useEffect(function () {
      if (!selectedTask) return;
      var el = typeof document !== "undefined" && document.querySelector && document.querySelector(".ceo-pack .ceo-detail, .ceo-pack .ceo-detail-error");
      if (el && el.scrollIntoView) { try { el.scrollIntoView({ behavior: "smooth", block: "start" }); } catch (_e) { el.scrollIntoView(); } }
    }, [selectedTask]);

    var summary = (data && data.summary) || null;
    var roster = (data && data.roster) || null;
    var org = (data && data.org) || null;
    var tasks = ((data && data.tasks) || {}).tasks || [];
    var activity = (data && data.activity) || null;
    var dailyBrief = (data && data.brief) || null;
    var passkeys = (data && data.passkeys) || null;
    var gateSettings = (data && data.gateSettings) || null;
    var approvals = (data && data.approvals) || null;
    var runs = ((data && data.runs) || {}).runs || [];

    // Board chips map to real lifecycle states: In Progress covers
    // assigned + running; Done covers completed + verified. Blocked,
    // failed, and rejected tasks show under All only.
    var BOARD_FILTERS = {
      all: null,
      proposed: ["proposed"],
      approved: ["approved"],
      "in-progress": ["assigned", "running"],
      done: ["completed", "verified"],
    };
    var filteredTasks = useMemo(function () {
      var q = filterText.trim().toLowerCase();
      var allowed = BOARD_FILTERS[filterStatus] || null;
      return tasks.filter(function (t) {
        if (selectedSeat && t.seat !== selectedSeat) return false;
        if (allowed && allowed.indexOf(t.status) === -1) return false;
        if (q && (t.title || "").toLowerCase().indexOf(q) === -1) return false;
        return true;
      });
    }, [tasks, selectedSeat, filterStatus, filterText]);

    // Chip counts come from the actual returned task data, not from
    // the seat/search-filtered view.
    function boardCount(key) {
      var allowed = BOARD_FILTERS[key];
      if (!allowed) return tasks.length;
      return tasks.filter(function (t) { return allowed.indexOf(t.status) !== -1; }).length;
    }

    function panelError(key, what) {
      if (!errors[key]) return null;
      return h(ErrorBox, { what: what, message: errors[key], onRetry: load });
    }

    // One write at a time per key: the button disables, the request runs,
    // success re-fetches everything (the 30s poll's change flash shows the
    // result), failure shows the server's detail string inline.
    // Seat agents: link each seat to an agent the owner already has
    // (POST /seats/{seat}/profile with no body), one seat at a time so the
    // banner can show which one is in progress. Nothing is created here:
    // a seat with no match stays unbound and is listed for the owner.
    function createSeatAgents(seatList) {
      if (seatSetup.current || !seatList.length) return;
      var queue = seatList.slice();
      var errs = [], needs = [];
      function next() {
        var seat = queue.shift();
        if (!seat) { setSeatSetup({ current: null, errors: errs, needs: needs }); load(); loadInstall(); return; }
        setSeatSetup({ current: seat, errors: errs.slice(), needs: needs.slice() });
        postJSON("/seats/" + encodeURIComponent(seat) + "/profile", {}).then(function (v) {
          if (v && v.outcome === "needs_choice") needs.push(seat);
          next();
        }, function (err) {
          errs.push(seat + " (" + parseApiErrorMessage(err) + ")");
          next();
        });
      }
      next();
    }

    // One seat, from its card: link (no body) or create ({create, share_keys}).
    function seatAgent(seat, body) {
      setAgentCard({ seat: seat, busy: true });
      postJSON("/seats/" + encodeURIComponent(seat) + "/profile", body || {}).then(function (v) {
        load(); loadInstall();
        if (v && v.outcome === "needs_choice") {
          setAgentCard({ seat: seat, message: "No agent of yours matches " + seat + " yet. Create one below, or link one by name with /ceo setup seats " +
            (seat === "Chief of Staff" ? "chief_of_staff" : seat) + "=<profile>." });
          return;
        }
        setAgentCard(v && v.next ? { seat: seat, done: true, message: (v.profile ? v.profile + " is ready. " : "") + v.next } : null);
      }, function (err) {
        setAgentCard({ seat: seat, error: parseApiErrorMessage(err) });
      });
    }

    function doWrite(key, promise) {
      setWriteError(null);
      setWriteBusy(key);
      promise.then(function () {
        setWriteBusy(null);
        load();
        if (selectedTaskId) {
          fetchJSON(API + "/tasks/" + encodeURIComponent(selectedTaskId)).then(
            function (v) { setSelectedTask(v); },
            function (err) { setSelectedTask({ _error: parseApiErrorMessage(err) }); });
        }
      }, function (err) {
        setWriteBusy(null);
        setWriteError(parseApiErrorMessage(err));
        load();
      });
      return promise;
    }

    function writeErrorBox() {
      if (!writeError) return null;
      return h("div", { className: "ceo-error", role: "alert" },
        h("strong", null, "That didn't go through. "),
        h("span", null, writeError),
        h(Button, { className: "ceo-retry", onClick: function () { setWriteError(null); } }, "Dismiss"));
    }

    function renderSummaryStrip() {
      if (errors.summary) return panelError("summary", "summary counts");
      if (!summary) return h("div", { className: "ceo-loading" }, "Loading summary…");
      var c = summary.tasks_by_status || {};
      var running = c.running || 0;
      var stuck = (c.blocked || 0) + (c.failed || 0);
      var pending = summary.pending_approvals || 0;
      // Each card jumps to where that number lives. A card with something
      // in it that needs eyes (running, stuck, waiting on you) animates.
      function stat(label, value, accent, icon, goTo, hint, hot) {
        return h("button", {
          type: "button",
          className: cn("ceo-stat", "ceo-stat-" + accent, hot && "ceo-stat-hot"),
          onClick: function () { setTab(goTo); },
          title: hint,
        },
          h("span", { className: "ceo-stat-top" },
            h("span", { className: "ceo-stat-icon", "aria-hidden": "true" }, icon),
            h("span", { className: "ceo-stat-label" }, label)),
          h("span", { className: "ceo-stat-value" }, String(value)));
      }
      var strip = h("div", { className: "ceo-stats" },
        stat("Waiting on you", pending, "gold", "◷", "approvals", pending ? "Waiting for you to approve" : "Nothing waiting on you", pending > 0),
        stat("Running now", running, "green", "▶", "activity", running ? "Work happening right now — see who's on it" : "Nothing running right now", running > 0),
        stat("Stuck", stuck, "amber", "⚠", "activity", stuck ? "Blocked or failed — needs a look" : "Nothing stuck", stuck > 0),
        stat("Done", c.completed || 0, "teal", "✓", "board", "Completed, not verified yet", false),
        stat("Verified by you", c.verified || 0, "plain", "✓✓", "board", "Done and checked by you", false));
      if (!summary.empty) return strip;
      return h("div", null, strip,
        h("p", { className: "ceo-note" }, "No tasks yet — the registry is empty. Ask any seat for something in the chat bar below, and it shows up here."));
    }

    function renderOrg() {
      if (errors.roster) return panelError("roster", "org chart");
      if (!roster) return h("div", { className: "ceo-loading" }, "Loading org chart…");
      var root = roster.org && roster.org.root;
      var seatTasks = selectedSeat
        ? tasks.filter(function (t) { return t.seat === selectedSeat; })
        : [];
      // Live Agent Activity side panel: real roster seats, newest activity
      // first. Name, seat, last-active time, live dot — no invented
      // "working on" lines.
      var liveSeats = (roster.seats || []).slice().sort(function (a, b) {
        var ta = a.last_activity ? new Date(a.last_activity).getTime() : 0;
        var tb = b.last_activity ? new Date(b.last_activity).getTime() : 0;
        return tb - ta;
      });
      var unboundSeats = (roster.seats || []).filter(function (n) { return !n.bound; });
      var mode = org ? org.mode : null;
      var allSeats = (roster.seats || []).map(function (n) { return n.seat; });
      return h("div", null,
        org && !mode ? renderModeChoice(allSeats) : null,
        seatSetup.current
          ? h("p", { className: "ceo-note" }, "Linking " + seatSetup.current + "'s agent…")
          : null,
        seatSetup.errors.length
          ? h("p", { className: "ceo-note ceo-setup-errors" }, "These need a look: " + seatSetup.errors.join("; "))
          : null,
        (seatSetup.needs || []).length && !seatSetup.current
          ? h("p", { className: "ceo-note" },
              "No agent of yours matches " + seatSetup.needs.join(", ") + " yet, so nothing was made. Press \u201cGive it an agent\u201d on " +
              (seatSetup.needs.length === 1 ? "that seat" : "each one") + " to create one.")
          : null,
        agentCard
          ? h(SeatAgentCard, {
              key: agentCard.seat, seat: agentCard.seat, busy: agentCard.busy, done: agentCard.done, error: agentCard.error, message: agentCard.message,
              onClose: function () { setAgentCard(null); },
              onLink: function () { seatAgent(agentCard.seat, {}); },
              onCreate: function (shareKeys) { seatAgent(agentCard.seat, { create: true, share_keys: !!shareKeys }); },
            })
          : null,
        mode === "seats" && unboundSeats.length && !seatSetup.current
          ? h("p", { className: "ceo-note" },
              unboundSeats.length + " of " + allSeats.length + " seats don't have their own agent yet. ",
              h("button", { type: "button", className: "ceo-linklike", onClick: function () { createSeatAgents(unboundSeats.map(function (n) { return n.seat; })); } }, "Link them"))
          : null,
        mode === "seats"
          ? h(TeamConnect, {
              install: install, seats: roster.seats || [], error: installErr,
              onRecheck: loadInstall,
            })
          : null,
        h("div", { className: "ceo-org-layout" },
          h("div", { className: "ceo-org-main" },
            root
              ? h("div", { className: "ceo-tree" },
                  h("ul", null, h(OrgNode, {
                    node: root, selectedSeat: selectedSeat, onSelectSeat: setSelectedSeat, changedSeats: changed.seats,
                    onCreateAgent: mode === "seats" ? function (seat) { setAgentCard({ seat: seat }); } : null, creatingSeat: (agentCard && agentCard.busy && agentCard.seat) || seatSetup.current,
                  })))
              : null,
            selectedSeat ? renderDetail() : null,
            selectedSeat ? h("div", { className: "ceo-seat-tasks" },
              h("div", { className: "ceo-seat-tasks-head" },
                h("h3", null, chatSeatDisplay(selectedSeat) + "'s tasks (" + seatTasks.length + ")"),
                h("button", { type: "button", className: "ceo-linklike", onClick: function () { setSelectedSeat(null); } }, "Show everyone")),
              seatTasks.length
                ? seatTasks.map(function (t) {
                    return h(TaskCard, { key: t.task_id, task: t, selected: selectedTaskId === t.task_id, onSelect: setSelectedTaskId, changed: changed.tasks[t.task_id] });
                  })
                : h(EmptyState, null, "No tasks for this seat yet."))
              : null),
          h("div", { className: "ceo-side" },
            renderYes(),
            h("div", { className: "ceo-talk-tip" },
              h("span", { className: "ceo-talk-kicker" }, "Just talk"),
              h("span", null, "\u201cAsk finance to price the January bundle\u201d or \u201cwhat's stuck today?\u201d Typed or by voice. No slash commands.")),
          h("div", { className: "ceo-live-panel" },
            h("h3", null, "Live activity"),
            liveSeats.length
              ? liveSeats.map(function (s) {
                  var live = isLive(s.last_activity);
                  return h("button", {
                    type: "button", key: s.seat, className: cn("ceo-live-row", selectedSeat === s.seat && "ceo-live-row-selected"),
                    onClick: function () { setSelectedSeat(selectedSeat === s.seat ? null : s.seat); },
                  },
                    h(Avatar, { node: s, small: true }),
                    h("span", { className: "ceo-live-row-main" },
                      h("span", { className: "ceo-live-row-name" }, s.display_name || s.seat),
                      h("span", { className: "ceo-live-row-meta" }, s.seat + " · " + (live ? "active now" : lastActiveText(s.last_activity)))),
                    live ? h("span", { className: "ceo-live-dot", title: "Active in the last 2 minutes" }) : null);
                })
              : h(EmptyState, null, "No seats yet."),
            roster.snapshot_loaded
              ? null
              : h("p", { className: "ceo-note" }, "Showing the default team — no install settings found yet.")))));
    }

    function approveTask(id, code, shown) {
      var path = "/tasks/" + encodeURIComponent(id) + "/approve";
      if (!code || !canUsePasskey(passkeys)) {
        doWrite("approve:" + id, postJSON(path, code ? { confirm: code } : {}));
        return;
      }
      // Stage 2 part 1: the owner's passkey signs exactly this action.
      doWrite("approve:" + id, postJSON(path + "/passkey", { confirm: code, origin: pageOrigin(), shown: shown || null }).then(function (b) {
        return pkGet(b.options).then(function (cred) {
          return postJSON(path, { confirm: code, passkey: { challenge_id: b.challenge_id, credential: cred } });
        });
      }));
    }

    function addPasskey(label) {
      doWrite("passkey:add", postJSON("/passkeys/register/begin", { origin: pageOrigin(), label: label }).then(function (b) {
        return pkCreate(b.options).then(function (cred) {
          return postJSON("/passkeys/register/finish", { challenge_id: b.challenge_id, credential: cred });
        });
      }).then(function (r) {
        if (!r || r.status !== "needs_endorsement") return r;
        return pkGet(r.options).then(function (cred) {
          return postJSON("/passkeys/register/endorse", { challenge_id: r.challenge_id, credential: cred });
        });
      }));
    }

    function removePasskey(credId) {
      doWrite("passkey:remove:" + credId, postJSON("/passkeys/remove/begin", { credential_id: credId, origin: pageOrigin() }).then(function (b) {
        return pkGet(b.options).then(function (cred) {
          return postJSON("/passkeys/remove/finish", { challenge_id: b.challenge_id, credential: cred });
        });
      }));
    }

    function signSetting(kind, value) {
      doWrite("gate:" + kind, postJSON("/gate/settings/begin", { kind: kind, value: value, origin: pageOrigin() }).then(function (b) {
        return pkGet(b.options).then(function (cred) {
          return postJSON("/gate/settings/finish", { kind: kind, challenge_id: b.challenge_id, credential: cred });
        });
      }));
    }
    function signAllowed(tools) { signSetting("allow", tools); }
    function signMode(mode) { signSetting("mode", mode); }

    function hideYes(id) {
      var next = hiddenYes.indexOf(id) === -1 ? hiddenYes.concat([id]) : hiddenYes;
      setHiddenYes(next); writeHiddenYes(next);
    }

    function renderYes() {
      if (!approvals) return null;
      var waiting = approvals.pending || [];
      var pending = waiting.filter(function (t) { return hiddenYes.indexOf(t.task_id) === -1; });
      var hiddenCount = waiting.length - pending.length;
      // A seat is open: keep its details in view, fold the cards to one line.
      if (selectedSeat && pending.length) {
        return h("div", { className: "ceo-yes ceo-yes-folded" },
          h("button", { type: "button", className: "ceo-linklike", onClick: function () { setSelectedSeat(null); } },
            pending.length + (pending.length === 1 ? " approval needs" : " approvals need") + " your yes · show"));
      }
      var seatsBy = {};
      (roster ? roster.seats || [] : []).forEach(function (s) { seatsBy[s.seat] = s; });
      return h("div", { className: "ceo-yes" },
        h("div", { className: "ceo-yes-heading" },
          h("h3", null, "Needs your yes"),
          h("span", { className: "ceo-kicker" }, pending.length ? "Nothing runs before you approve" : "All clear")),
        writeError && tab === "org" ? writeErrorBox() : null,
        pending.length
          ? pending.slice(0, 3).map(function (t) {
              var s = seatsBy[t.seat];
              return h(YesCard, {
                key: t.task_id, task: t, busy: writeBusy, onHide: hideYes,
                seatName: s ? seatTitle(s) : (t.seat || "an unassigned seat"),
                onApprove: approveTask,
                onOpen: function () { setSelectedTaskId(t.task_id); setTab("approvals"); },
              });
            })
          : h(EmptyState, null, hiddenCount ? "You hid the cards that are waiting." : "Nothing is waiting on you."),
        hiddenCount
          ? h("button", { type: "button", className: "ceo-linklike", onClick: function () { setHiddenYes([]); writeHiddenYes([]); } },
              "Show " + hiddenCount + " hidden card" + (hiddenCount === 1 ? "" : "s"))
          : null,
        pending.length > 3
          ? h("button", { type: "button", className: "ceo-linklike", onClick: function () { setTab("approvals"); } },
              "See all " + pending.length + " on the Approvals tab")
          : null);
    }

    // How the team works. Shown on the org chart until a choice is made,
    // and in Settings any time after.
    function renderModeChoice(allSeats, compact) {
      var mode = org ? org.mode : null;
      function pick(next) {
        if (next === mode) return;
        doWrite("org-mode", postJSON("/org/mode", { mode: next })).then(function () {
          if (next === "seats") createSeatAgents(allSeats);
        }, function () {});
      }
      return h("div", { className: cn("ceo-mode", compact && "ceo-mode-compact"), role: "radiogroup", "aria-label": "How do you want your team to work?" },
        compact ? null : h("strong", null, "How do you want your team to work?"),
        h("button", {
          type: "button", role: "radio", "aria-checked": mode === "single" ? "true" : "false",
          className: cn("ceo-mode-option", mode === "single" && "ceo-mode-on"),
          disabled: writeBusy === "org-mode" || !!seatSetup.current,
          onClick: function () { pick("single"); },
        },
          h("strong", null, "One agent does every job"),
          h("span", null, "Simple. Nothing new gets made.")),
        h("button", {
          type: "button", role: "radio", "aria-checked": mode === "seats" ? "true" : "false",
          className: cn("ceo-mode-option", mode === "seats" && "ceo-mode-on"),
          disabled: writeBusy === "org-mode" || !!seatSetup.current,
          onClick: function () { pick("seats"); },
        },
          h("strong", null, "Every job gets its own agent"),
          h("span", null, "Each has its own memory and chats. Uses the agents you already have; you choose before anything new is made.")));
    }

    // v0.7 phase 2: today's brief, read from the CEO board (GET /brief/daily).
    function renderTodayBrief() {
      if (errors.brief) return h("p", { className: "ceo-note" }, "Today's brief couldn't load: " + errors.brief);
      if (!dailyBrief) return null;
      var c = dailyBrief.counts || {};
      var bits = [];
      if (c.shipped) bits.push(c.shipped + " shipped");
      if (c.running) bits.push(c.running + " running");
      if (c.stuck) bits.push(c.stuck + " stuck");
      if (c.blocked) bits.push(c.blocked + " blocked");
      if (c.overdue) bits.push(c.overdue + " late");
      if (c.due_today) bits.push(c.due_today + " due today");
      if (c.waiting_approval) bits.push(c.waiting_approval + " waiting for your yes");
      if (c.goal_drafts) bits.push(c.goal_drafts + " goal" + (c.goal_drafts === 1 ? "" : "s") + " to confirm");
      if (c.to_verify) bits.push(c.to_verify + " to verify");
      var top = dailyBrief.top3 || [];
      return h("div", { className: "ceo-activity-panel ceo-today" },
        h("h3", null, "Today · " + dailyBrief.date),
        h("p", { className: "ceo-note" }, bits.length ? bits.join(" · ") : "A quiet day on the board."),
        top.length
          ? h("ol", { className: "ceo-history" }, top.map(function (x) {
              return h("li", { key: x.kind + ":" + (x.task_id || x.run_id) },
                h("button", {
                  type: "button", className: "ceo-btn ceo-link",
                  onClick: function () { if (x.task_id) setSelectedTaskId(x.task_id); else setTab("approvals"); },
                }, x.text));
            }))
          : h(EmptyState, null, "Nothing needs you right now."),
        h("p", { className: "ceo-note" }, "Read from the CEO board only. In chat: /daily-brief."));
    }

    function renderActivity() {
      if (errors.activity) return panelError("activity", "activity");
      if (!activity) return h("div", { className: "ceo-loading" }, "Loading activity…");
      var hist = activity.recent_history || [];
      return h("div", null,
        renderTodayBrief(),
        h("div", { className: "ceo-activity-panels" },
          h("div", { className: "ceo-activity-panel" },
            h("h3", null, "Running now (" + (activity.running || []).length + ")"),
            (activity.running || []).length
              ? activity.running.map(function (t) {
                  return h(TaskCard, { key: t.task_id, task: t, selected: selectedTaskId === t.task_id, onSelect: setSelectedTaskId, changed: changed.tasks[t.task_id] });
                })
              : h(EmptyState, null, "Nothing running right now.")),
          h("div", { className: "ceo-activity-panel" },
            h("h3", null, "Blocked / stuck (" + (activity.stuck || []).length + ")"),
            (activity.stuck || []).length
              ? activity.stuck.map(function (t) {
                  return h(TaskCard, { key: t.task_id, task: t, selected: selectedTaskId === t.task_id, onSelect: setSelectedTaskId, changed: changed.tasks[t.task_id] });
                })
              : h(EmptyState, null, "Nothing blocked or stuck."))),
        h("h3", null, "Recent execution history"),
        hist.length
          ? h("ul", { className: "ceo-history" }, hist.map(function (ev) {
              return h("li", { key: String(ev.id), className: changed.history[ev.id] ? "ceo-history-new" : undefined },
                h("span", null, (ev.title || ev.task_id)),
                h("span", { className: "ceo-history-meta" },
                  " · " + (ev.from_status || "—") + " → " + ev.to_status + " · " + (ev.actor || "system") + " · " + timeOrUnknown(ev.at)),
                ev.note ? h("span", { className: "ceo-history-note" }, " — " + ev.note) : null);
            }))
          : h(EmptyState, null, "No recorded activity yet."));
    }

    function renderBoard() {
      if (errors.tasks) return panelError("tasks", "task board");
      if (!data || !data.tasks) return h("div", { className: "ceo-loading" }, "Loading tasks…");
      var chips = [
        { id: "all", label: "All" },
        { id: "proposed", label: "Proposed" },
        { id: "approved", label: "Approved" },
        { id: "in-progress", label: "In Progress" },
        { id: "done", label: "Done" },
      ];
      return h("div", null,
        h("div", { className: "ceo-board-head" },
          h(Button, {
            className: cn("ceo-new-task", createOpen && "ceo-new-task-open"),
            onClick: function () { setCreateOpen(!createOpen); },
            "aria-expanded": createOpen ? "true" : "false",
          }, createOpen ? "Close" : "+ New task"),
          h("span", { className: "ceo-note" }, "Or just ask any seat in the chat bar.")),
        createOpen
          ? h("div", { className: "ceo-create-panel" },
              h("h3", null, "New task"),
              h(CreateTaskForm, {
                runs: runs,
                seats: roster ? roster.seats : [],
                busy: writeBusy === "create",
                onCreate: function (fields) {
                  return doWrite("create", postJSON("/tasks", fields)).then(function (v) { setCreateOpen(false); return v; });
                },
              }))
          : null,
        h("div", { className: "ceo-filters" },
          h("div", { className: "ceo-chips", role: "tablist" },
            chips.map(function (c) {
              return h(Button, {
                key: c.id,
                className: cn("ceo-chip", filterStatus === c.id && "ceo-chip-active"),
                onClick: function () { setFilterStatus(c.id); },
              }, c.label, h("span", { className: "ceo-chip-count" }, "(" + boardCount(c.id) + ")"));
            })),
          h(Label, null, "Seat"),
          h("select", {
            className: "ceo-select", value: selectedSeat || "",
            onChange: function (e) { setSelectedSeat(e.target.value || null); },
          },
            h("option", { value: "" }, "All seats"),
            (roster ? roster.seats : []).map(function (s) {
              return h("option", { key: s.seat, value: s.seat }, s.display_name || s.seat);
            })),
          h(Input, {
            className: "ceo-search", placeholder: "Search tasks…",
            value: filterText, onChange: function (e) { setFilterText(e.target.value); },
          })),
        writeErrorBox(),
        renderDetail(),
        tasks.length === 0
          ? h(EmptyState, null, "No tasks in the registry yet. Ask any seat in chat, or press New task above. It shows up here with its real status.")
          : filteredTasks.length === 0
            ? h(EmptyState, null, "No tasks in this view.")
            : filterStatus === "all"
              ? renderColumns(filteredTasks)
              : filteredTasks.map(function (t) {
                  return h(TaskCard, { key: t.task_id, task: t, selected: selectedTaskId === t.task_id, onSelect: setSelectedTaskId, changed: changed.tasks[t.task_id] });
                }));
    }

    // Task details, on whichever tab the task was tapped.
    function renderDetail() {
      return selectedTask
          ? (selectedTask._error
              ? h("div", { className: "ceo-detail-error" },
                  h(ErrorBox, { what: "task detail", message: selectedTask._error, onRetry: function () { setSelectedTaskId(null); } }))
              : h(TaskDetail, {
                  detail: selectedTask,
                  onClose: function () { setSelectedTaskId(null); },
                  seats: roster ? roster.seats : [],
                  assignBusy: writeBusy === "assign:" + selectedTask.task_id,
                  onAssign: function (seat) {
                    doWrite("assign:" + selectedTask.task_id,
                      postJSON("/tasks/" + encodeURIComponent(selectedTask.task_id) + "/assign", { owner: seat }));
                  },
                  startBusy: writeBusy === "start:" + selectedTask.task_id,
                  onStart: function () {
                    doWrite("start:" + selectedTask.task_id,
                      postJSON("/tasks/" + encodeURIComponent(selectedTask.task_id) + "/start", {}));
                  },
                  completeBusy: writeBusy === "complete:" + selectedTask.task_id,
                  onComplete: function () {
                    doWrite("complete:" + selectedTask.task_id,
                      postJSON("/tasks/" + encodeURIComponent(selectedTask.task_id) + "/complete", {}));
                  },
                }))
          : null;
    }

    // v0.7: the board as status columns, the same lanes as Hermes Kanban.
    var BOARD_COLUMNS = [
      { id: "proposed", label: "Proposed", statuses: ["proposed"] },
      { id: "approved", label: "Approved", statuses: ["approved", "assigned"] },
      { id: "running", label: "Running", statuses: ["running"] },
      { id: "stuck", label: "Stuck", statuses: ["blocked", "failed"] },
      { id: "done", label: "Done", statuses: ["completed", "verified"] },
    ];
    function renderColumns(list) {
      var rejected = list.filter(function (t) { return t.status === "rejected"; }).length;
      return h("div", null,
        h("div", { className: "ceo-columns" },
          BOARD_COLUMNS.map(function (col) {
            var rows = list.filter(function (t) { return col.statuses.indexOf(t.status) !== -1; });
            return h("div", { key: col.id, className: "ceo-column ceo-column-" + col.id },
              h("div", { className: "ceo-column-head" },
                h("span", { className: "ceo-column-title" }, col.label),
                h("span", { className: "ceo-column-count" }, String(rows.length)),
                col.id === "proposed"
                  ? h("button", {
                      type: "button", className: "ceo-column-add", title: "New task",
                      onClick: function () { setCreateOpen(true); if (window.scrollTo) window.scrollTo({ top: 0, behavior: "smooth" }); },
                    }, "+ Add")
                  : null),
              rows.length
                ? rows.map(function (t) {
                    return h(TaskCard, { key: t.task_id, task: t, selected: selectedTaskId === t.task_id, onSelect: setSelectedTaskId, changed: changed.tasks[t.task_id] });
                  })
                : h("span", { className: "ceo-column-empty" }, "Nothing here"));
          })),
        rejected
          ? h("p", { className: "ceo-note" }, rejected + " rejected task" + (rejected === 1 ? " is" : "s are") + " hidden from the columns.")
          : null);
    }

    function renderApprovals() {
      if (errors.approvals) return panelError("approvals", "approvals");
      if (!approvals) return h("div", { className: "ceo-loading" }, "Loading approvals…");
      var pending = approvals.pending || [];
      var hist = approvals.history || [];
      return h("div", null,
        writeErrorBox(),
        renderDetail(),
        (approvals.goal_drafts || []).length
          ? h("div", null,
              h("h3", null, "Goals waiting for you (" + approvals.goal_draft_count + ")"),
              approvals.goal_drafts.map(function (d) {
                return h(GoalDraftCard, {
                  key: d.run_id, draft: d, busy: writeBusy,
                  onConfirm: function (id, code) { doWrite("confirm:" + id, postJSON("/runs/" + encodeURIComponent(id) + "/confirm", { confirm: code })); },
                  onDiscard: function (id) { doWrite("discard:" + id, postJSON("/runs/" + encodeURIComponent(id) + "/discard", {})); },
                });
              }))
          : null,
        h("h3", null, "Pending owner approval (" + approvals.pending_count + ")"),
        pending.length
          ? pending.map(function (t) {
              return h(ApprovalRow, {
                key: t.task_id, task: t,
                selected: selectedTaskId === t.task_id, onSelect: setSelectedTaskId,
                changed: changed.tasks[t.task_id],
                seats: roster ? roster.seats : [],
                busy: writeBusy,
                blocking: !!(gateSettings && gateSettings.blocking),
                onApprove: approveTask,
                onReject: function (id) { doWrite("reject:" + id, postJSON("/tasks/" + encodeURIComponent(id) + "/reject", {})); },
                onAssign: function (id, seat) { doWrite("assign:" + id, postJSON("/tasks/" + encodeURIComponent(id) + "/assign", { owner: seat })); },
              });
            })
          : h(EmptyState, null, "No pending owner approvals."),
        h("h3", null, "What you approved or rejected"),
        hist.length
          ? h("ul", { className: "ceo-history" }, hist.map(function (ev) {
              return h("li", { key: String(ev.id) },
                h("span", null, (ev.title || ev.task_id) + (ev.to_status === "rejected" ? " — rejected" : " — approved")),
                h("span", { className: "ceo-history-meta" },
                  " · by " + (ev.actor || "unknown") + " · " + timeOrUnknown(ev.at)));
            }))
          : h(EmptyState, null, "Nothing approved or rejected yet."),
        h("p", { className: "ceo-note" }, approvals.decisions_note || ""),
        h(PasskeyPanel, { passkeys: passkeys, error: errors.passkeys, busy: writeBusy, onAdd: addPasskey, onRemove: removePasskey }),
        h(BlockingPanel, { settings: gateSettings, busy: writeBusy, canSign: canUsePasskey(passkeys), onMode: signMode }),
        h(LowRiskPanel, { settings: gateSettings, busy: writeBusy, canSign: canUsePasskey(passkeys), onSign: signAllowed }),
        h(SafetyPanel, { settings: gateSettings, error: errors.gateSettings, busy: writeBusy, canSign: canUsePasskey(passkeys), onSign: signAllowed }));
    }

    var pendingCount = approvals ? (approvals.pending_count || 0) : 0;
    var tabs = [
      { id: "org", label: "Team" },
      { id: "board", label: "Board" },
      { id: "approvals", label: pendingCount ? "Approvals · " + pendingCount : "Approvals" },
      { id: "activity", label: "Activity" },
    ];

    function openBrowser() {
      var raw = (browserUrl || "").trim();
      if (!raw) return;
      var url = /^[a-z][a-z0-9+.-]*:/i.test(raw) ? raw : ("https://" + raw);
      if (!/^https?:/i.test(url)) return;
      if (typeof SDK.openExternal === "function") SDK.openExternal(url);
      else window.open(url, "_blank", "noopener,noreferrer");
      setBrowserOpen(false);
    }

    var allSeatNames = roster ? (roster.seats || []).map(function (n) { return n.seat; }) : [];

    return h("div", { className: "ceo-pack" },
      h("div", { className: "ceo-topbar" },
        h("div", { className: "ceo-brand-row" },
        h("span", { className: "ceo-brand", "aria-label": "myCEO Pack" },
          h("span", { className: "ceo-brand-my" }, "my"), "CEO Pack"),
        h("div", { className: "ceo-tabs", role: "tablist" },
          tabs.map(function (t) {
            return h("button", {
              key: t.id, type: "button", role: "tab", "aria-selected": tab === t.id ? "true" : "false",
              className: cn("ceo-tab", tab === t.id && "ceo-tab-active"),
              onClick: function () { setTab(t.id); },
            }, t.label);
          }))),
        h("div", { className: "ceo-toolbar" },
          org
            ? h("button", {
                type: "button",
                className: cn("ceo-tool ceo-tool-power", org.ceo_on ? "ceo-tool-on" : "ceo-tool-off"),
                title: org.ceo_on ? "myCEO Pack is on for your whole team. Click to turn it off everywhere." : "myCEO Pack is off for your whole team. Click to turn it on everywhere.",
                disabled: writeBusy === "org-on",
                onClick: function () { doWrite("org-on", postJSON("/org/on", { on: !org.ceo_on })); },
              }, h("span", { className: "ceo-dot " + (org.ceo_on ? "ceo-dot-ok" : "ceo-dot-off") }), org.ceo_on ? "Team on" : "Team off")
            : null,
          h("button", {
            type: "button", className: cn("ceo-tool ceo-tool-icon", chatOpen && "ceo-tool-active"),
            title: chatOpen ? "Hide the chat bar" : "Show the chat bar", "aria-pressed": chatOpen ? "true" : "false",
            onClick: function () { setChatOpen(!chatOpen); },
          }, h(Icon, { name: "chat" })),
          h("button", { type: "button", className: "ceo-tool ceo-tool-icon", title: "Refresh now", onClick: load },
            h("span", { className: loading ? "ceo-spin" : "" }, h(Icon, { name: "refresh" }))),
          h("span", { className: "ceo-pop-anchor" },
            h("button", {
              type: "button", className: cn("ceo-tool ceo-tool-icon", browserOpen && "ceo-tool-active"),
              title: "Open a web page", onClick: function () { setBrowserOpen(!browserOpen); setSettingsOpen(false); },
            }, h(Icon, { name: "globe" })),
            h(Popover, { open: browserOpen, onClose: function () { setBrowserOpen(false); }, label: "Open a web page" },
              h("strong", null, "Open a web page"),
              h("form", {
                className: "ceo-pop-row",
                onSubmit: function (e) { e.preventDefault(); openBrowser(); },
              },
                h("input", {
                  className: "ceo-pop-input", autoFocus: true, placeholder: "example.com",
                  value: browserUrl, onChange: function (e) { setBrowserUrl(e.target.value); },
                  "aria-label": "Web address",
                }),
                h("button", { type: "submit", className: "ceo-btn ceo-btn-primary", disabled: !browserUrl.trim() }, "Open")),
              typeof SDK.openBrowserPane === "function"
                ? h("button", {
                    type: "button", className: "ceo-btn",
                    onClick: function () { SDK.openBrowserPane(); setBrowserOpen(false); },
                  }, "Open the Hermes browser")
                : null,
              h("p", { className: "ceo-note" }, typeof SDK.openBrowserPane === "function"
                ? "The Hermes browser opens beside your chats, so you can sign in to the sites your agents need. A web address opens in your usual browser."
                : "Opens in a new tab, so you can sign in to the sites your agents need."))),
          h("span", { className: "ceo-pop-anchor" },
            h("button", {
              type: "button", className: cn("ceo-tool ceo-tool-icon", settingsOpen && "ceo-tool-active"),
              title: "Settings", onClick: function () { setSettingsOpen(!settingsOpen); setBrowserOpen(false); },
            }, h(Icon, { name: "gear" })),
            h(Popover, { open: settingsOpen, onClose: function () { setSettingsOpen(false); }, label: "myCEO Pack settings" },
              h("strong", null, "Settings"),
              h("div", { className: "ceo-pop-section" },
                h("span", { className: "ceo-pop-label" }, "myCEO Pack for your whole team"),
                org
                  ? h("button", {
                      type: "button", className: cn("ceo-switch", org.ceo_on && "ceo-switch-on"), role: "switch",
                      "aria-checked": org.ceo_on ? "true" : "false", disabled: writeBusy === "org-on",
                      onClick: function () { doWrite("org-on", postJSON("/org/on", { on: !org.ceo_on })); },
                    }, h("span", { className: "ceo-switch-knob" }), org.ceo_on ? "On" : "Off")
                  : null),
              h("div", { className: "ceo-pop-section ceo-pop-col" },
                h("span", { className: "ceo-pop-label" }, "How your team works"),
                org ? renderModeChoice(allSeatNames, true) : null,
                org && org.mode === "seats"
                  ? h("button", {
                      type: "button", className: "ceo-linklike", disabled: !!seatSetup.current,
                      title: "Match each seat to its agent again (uses the agents you already have first)",
                      onClick: function () { createSeatAgents(allSeatNames); setSettingsOpen(false); setTab("org"); },
                    }, seatSetup.current ? "Linking…" : "Link seats to agents again")
                  : null),
              h("div", { className: "ceo-pop-section" },
                h("span", { className: "ceo-pop-label" }, "Fade the chat bar when you're not using it"),
                h("button", {
                  type: "button", className: cn("ceo-switch", chatFade && "ceo-switch-on"), role: "switch",
                  "aria-checked": chatFade ? "true" : "false",
                  onClick: function () { writePref(CHAT_FADE_KEY, !chatFade); setChatFade(!chatFade); },
                }, h("span", { className: "ceo-switch-knob" }), chatFade ? "On" : "Off")),
              h("p", { className: "ceo-note" }, loading ? "Refreshing…" : "Updated " + timeOrUnknown(summary ? summary.generated_at : null) + ". Refreshes every 30 seconds.")))),
      ),
      renderSummaryStrip(),
      writeError && tab !== "board" && tab !== "approvals" ? writeErrorBox() : null,
      h("div", { className: "ceo-main-row" },
        h("div", { className: "ceo-panel" },
          tab === "org" ? renderOrg()
            : tab === "activity" ? renderActivity()
            : tab === "board" ? renderBoard()
            : renderApprovals())),
      h(ChatBin, {
        seats: roster ? roster.seats : [],
        headSeat: roster ? roster.head_seat : null,
        selectedSeat: selectedSeat,
        open: chatOpen,
        fade: chatFade,
        installed: install ? install.installed : null,
        ceoOn: org ? org.ceo_on : true,
        blocking: !!(gateSettings && gateSettings.blocking),
        onClose: function () { setChatOpen(false); },
      }));
  }

  REGISTRY.register("ceo-pack", CEOPackPage);
})();
