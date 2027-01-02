"""Key handling in the live test, with made-up keys and a pretend provider on this computer.  python test_keys.py"""
import argparse, importlib.util, json, os, sys, tempfile, threading, unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

TMP = tempfile.mkdtemp(prefix="myceo-keys-"); os.environ["MYCEO_TEST_DIR"] = TMP
FILE = Path(os.environ.get("KIT_FILE") or Path(__file__).with_name("myceo_live_test.py"))
spec = importlib.util.spec_from_file_location("kit", FILE); kit = importlib.util.module_from_spec(spec); spec.loader.exec_module(kit)
ANT, XAI = "sk-ant-api03-" + "FAKEfake12" * 4, "xai-" + "FAKEfake34" * 5
SEEN = []


class Fake(BaseHTTPRequestHandler):
    status, moved, say = 200, None, None
    def log_message(self, *a): pass
    def do_POST(self):
        self.rfile.read(int(self.headers["content-length"])); SEEN.append((self.path, self.headers.get("x-api-key"), self.headers.get("authorization")))
        body = json.dumps({"error": {"message": self.say or "invalid x-api-key " + ANT}} if self.status >= 400 else {"ok": 1}).encode()
        self.send_response(302 if self.moved else self.status)
        if self.moved: self.send_header("location", self.moved)
        self.send_header("content-length", str(len(body))); self.end_headers(); self.wfile.write(body)
    def do_GET(self):
        SEEN.append(("GET " + self.path, self.headers.get("x-api-key"), self.headers.get("authorization"))); self.send_response(404); self.send_header("content-length", "0"); self.end_headers()


class Keys(unittest.TestCase):
    def setUp(self):
        SEEN.clear(); Fake.status, Fake.moved, Fake.say = 200, None, None
        self.root = Path(tempfile.mkdtemp(dir=TMP)); self.config = {"provider": "anthropic", "default": "claude-opus-5-5"}
        for p in (mock.patch.dict(os.environ), mock.patch.object(kit, "run", lambda a, *x, **k: (0, json.dumps(self.config)))):
            p.start(); self.addCleanup(p.stop)
        for k in list(os.environ):
            if k.endswith("_API_KEY"): del os.environ[k]

    def env(self, text): (self.root / ".env").write_bytes(text.encode())
    def read(self, text): self.env(text); return kit.read_env(self.root / ".env")
    def setup_(self, **k): return kit.model_setup(self.root, **k)

    def test_a_blank_value_is_blank_and_never_the_next_line(self):
        for end in ("\n", "\r\n", "\r"):
            got = self.read(end.join(["ANTHROPIC_API_KEY=", "XAI_API_KEY=" + XAI, "EMPTY=   ", "Q=''", ""]))
            self.assertEqual(got, {"ANTHROPIC_API_KEY": "", "XAI_API_KEY": XAI, "EMPTY": "", "Q": ""})

    def test_quotes_comments_export_and_spaces(self):
        got = self.read('\ufeff# ANTHROPIC_API_KEY=old\nexport A="one"  # note\nB = two # note\nC=\'th#ree\'\nD=#note\n  E=a#b\nnot a line\nF="never closed\nG=ok\nA=last\n')
        self.assertEqual(got, {"A": "last", "B": "two", "C": "th#ree", "D": "", "E": "a#b", "F": "", "G": "ok"})

    def test_what_happened_on_the_laptop_now_stops_and_borrows_nothing(self):
        self.env("ANTHROPIC_API_KEY=\nXAI_API_KEY=%s\n" % XAI)
        model, extra, how = self.setup_()
        self.assertIsNone(model); self.assertEqual(extra, {}); self.assertIn("ANTHROPIC_API_KEY is blank", how); self.assertIn("XAI_API_KEY", how); self.assertNotIn(XAI, how)

    def test_a_key_that_belongs_to_someone_else_is_refused(self):
        for bad in (XAI, "XAI_API_KEY=" + XAI, "sk-or-v1-" + "a1" * 20, "sk-proj-" + "a1" * 20, "sk-ant-oat01-" + "a1" * 20, ANT + " " + XAI, "changeme"):
            self.env("ANTHROPIC_API_KEY=%s\n" % bad)
            model, extra, how = self.setup_(); self.assertIsNone(model, bad); self.assertEqual(extra, {}); self.assertNotIn(bad, how); self.assertIn("doesn't look like", how)
        self.config = {"provider": "xai", "default": "grok-4.6"}; self.env("XAI_API_KEY=%s\n" % ANT); self.assertIsNone(self.setup_()[0])

    def test_the_right_key_is_used_and_only_that_one(self):
        self.env("ANTHROPIC_API_KEY='%s'\nXAI_API_KEY=%s\n" % (ANT, XAI))
        model, extra, _ = self.setup_(); self.assertEqual((model["provider"], extra), ("anthropic", {"ANTHROPIC_API_KEY": ANT}))

    def test_a_key_is_not_sent_to_another_address(self):
        self.env("ANTHROPIC_API_KEY=%s\n" % ANT)
        for url in ("https://api.x.ai/v1", "http://api.anthropic.com", "https://api.anthropic.com.evil.example", "https://evil@api.anthropic.com", "https://api.anthropic.com:8443", "https://my-proxy.example"):
            self.config["base_url"] = url; model, extra, how = self.setup_(); self.assertIsNone(model, url); self.assertEqual(extra, {})
        self.config["base_url"] = "https://api.anthropic.com"; self.assertEqual(self.setup_()[1], {"ANTHROPIC_API_KEY": ANT})

    def test_xai_only_when_asked_for(self):
        self.env("ANTHROPIC_API_KEY=\nXAI_API_KEY=%s\n" % XAI)
        self.assertIsNone(self.setup_()[0])
        model, extra, how = self.setup_(use="xai"); self.assertEqual((model["provider"], model["default"], extra), ("xai", "grok-4.6", {"XAI_API_KEY": XAI}))
        self.assertEqual(self.setup_(use="xai", name="grok-4.5")[0]["default"], "grok-4.5")

    def test_the_test_home_gets_no_other_key_or_address(self):
        dirty = {"PATH": "/bin", "ANTHROPIC_TOKEN": "a", "CLAUDE_CODE_OAUTH_TOKEN": "b", "OPENAI_API_KEY": "c", "ANTHROPIC_BASE_URL": "d", "AWS_SECRET_ACCESS_KEY": "e", "HERMES_HOME": "f", "GH_TOKEN": "g", "HTTPS_PROXY": "h"}
        self.assertEqual(kit.bare(dirty), {"PATH": "/bin", "HTTPS_PROXY": "h"})
        kit.HOME.mkdir(exist_ok=True); kit.settings({"provider": "anthropic"}); self.assertIs(json.loads((kit.HOME / "config.yaml").read_text())["auth"]["adopt_external_logins"], False)

    def probe(self, prov, key, **k):
        srv = HTTPServer(("127.0.0.1", 0), Fake); threading.Thread(target=srv.serve_forever, daemon=True).start(); self.addCleanup(srv.server_close); self.addCleanup(srv.shutdown)
        base = "http://127.0.0.1:%d" % srv.server_port
        with mock.patch.dict(kit.PROVIDERS, {prov: dict(kit.PROVIDERS[prov], base=base)}):
            return kit.probe({"provider": prov, "default": "m"}, {kit.PROVIDERS[prov]["key"]: key})

    def test_one_small_question_shows_a_good_or_bad_key(self):
        ok, how = self.probe("anthropic", ANT); self.assertTrue(ok, how); self.assertEqual(SEEN, [("/v1/messages", ANT, None)])
        SEEN.clear(); ok, how = self.probe("xai", XAI); self.assertTrue(ok, how); self.assertEqual(SEEN, [("/chat/completions", None, "Bearer " + XAI)])
        Fake.status = 401; ok, how = self.probe("anthropic", ANT); self.assertFalse(ok); self.assertIn("401", how); self.assertNotIn(ANT, how)

    def test_wrong_key_no_credit_and_limit_read_differently(self):
        for prov, status, said, kind in (
                ("anthropic", 401, "invalid x-api-key", "WRONG KEY"), ("xai", 400, "Incorrect API key provided: xa***34.", "WRONG KEY"),
                ("anthropic", 400, "Your credit balance is too low to access the Anthropic API. Please go to Plans & Billing.", "NO CREDIT LEFT"),
                ("xai", 403, "Your newly created team doesn't have any credits or licenses yet.", "NO CREDIT LEFT"), ("openai-api", 429, "You exceeded your current quota, please check your plan and billing details. insufficient_quota", "NO CREDIT LEFT"),
                ("openrouter", 402, "Insufficient credits", "NO CREDIT LEFT"), ("anthropic", 429, "This request would exceed your organization's rate limit", "LIMIT REACHED"),
                ("anthropic", 400, "You have reached your specified API usage limits. You will regain access on 2027-02-01", "LIMIT REACHED"),
                ("anthropic", 404, "model: claude-x", "WRONG MODEL"), ("anthropic", 529, "Overloaded", "PROVIDER TROUBLE"), ("xai", 403, "no permission", "NOT ALLOWED")):
            Fake.status, Fake.say = status, said; key = {"anthropic": ANT, "xai": XAI, "openai-api": "sk-proj-" + "a1" * 20, "openrouter": "sk-or-v1-" + "a1" * 20}[prov]
            ok, how = self.probe(prov, key); self.assertFalse(ok); self.assertTrue(how.startswith(kind + ":"), (kind, how))

    def test_running_dry_in_the_middle_stops_the_run(self):
        with mock.patch.object(kit, "t", lambda *a: (1, "The call failed.\n\nProvider said: HTTP 400: Your credit balance is too low to access the Anthropic API.\n")):
            kit.W.mkdir(exist_ok=True)
            with self.assertRaises(kit.Stop) as e: kit.say("hi")
            self.assertIn("NO CREDIT LEFT", str(e.exception))
        with mock.patch.object(kit, "t", lambda *a: (0, "The rate limit for this plan is 5 a day.")): kit.say("hi")
        self.addCleanup(setattr, kit, "PLAN", ""); kit.PLAN = "chatgpt"
        for said in ('Billing or credits exhausted: HTTP 429: {"error": "The usage limit has been reached"}\n\nOpenai Codex reported that billing, credits, or account entitlement is exhausted for gpt-6-luna.',
                     "Provider reported usage/credit exhaustion (unverified \u2014 the same error can be a content-filter rejection, not billing): HTTP 429: usage_limit_reached"):
            with mock.patch.object(kit, "t", lambda *a: (1, said)):
                with self.assertRaises(kit.Stop) as e: kit.say("hi")
                self.assertTrue(str(e.exception).startswith("LIMIT REACHED:"), e.exception)

    def proxied(self, status="  [xai     ] xAI Grok OAuth — ready", rows="", before=None):
        """model_setup with Hermes' proxy played by a small server here. Returns its answer and how the proxy was started."""
        started = []; test = self
        class P:
            def __init__(s, args, **k):
                started.append(args); s.srv = HTTPServer(("127.0.0.1", int(args[-1])), Fake); threading.Thread(target=s.srv.serve_forever, daemon=True).start()
                (test.root / "proxy_token").write_text("local-pass-1234"); s.up = True
            def poll(s): return None if s.up else 0
            def terminate(s): s.up = False; s.srv.shutdown(); s.srv.server_close()
            def wait(s, t=0): return 0
        def hermes(a, *x, **k): return (0, status if a[:2] == ["proxy", "status"] else rows if a[:2] == ["auth", "list"] else json.dumps(self.config))
        kit.W.mkdir(exist_ok=True); kit.HAD_TOKEN = bool(before)
        for p in (mock.patch.object(kit, "run", hermes), mock.patch.object(kit.subprocess, "Popen", P), mock.patch.object(kit, "processes", lambda: [])): p.start(); self.addCleanup(p.stop)
        self.addCleanup(setattr, kit, "VIA", None); self.addCleanup(kit.proxy_off)
        return started

    def test_the_grok_plan_goes_through_hermes_own_proxy_and_never_the_key(self):
        started = self.proxied(); self.env("ANTHROPIC_API_KEY=\nXAI_API_KEY=%s\n" % XAI)
        self.assertIsNone(self.setup_()[0]); self.assertEqual(started, [], "only when asked for")
        model, extra, how = self.setup_(use="xai-sign-in")
        self.assertEqual(started[0][1:5], ["proxy", "start", "--provider", "xai"]); self.assertEqual((model["provider"], model["default"]), ("xai", "grok-4.6"))
        self.assertTrue(model["base_url"].startswith("http://127.0.0.1:")); self.assertEqual(extra, {"XAI_API_KEY": "local-pass-1234", "XAI_BASE_URL": model["base_url"]})
        ok, said = kit.probe(model, extra); self.assertTrue(ok, said); self.assertEqual(SEEN, [("/v1/responses", None, "Bearer local-pass-1234")])

    def test_a_used_up_plan_a_refused_plan_and_an_ended_sign_in_read_differently(self):
        self.proxied(); model, extra, _ = self.setup_(use="xai-sign-in")
        for status, said, kind in ((429, "You've reached your usage limit for this period", "LIMIT REACHED"), (429, "Too many requests", "LIMIT REACHED"), (401, "No available xAI OAuth credentials found. Run `hermes auth reset xai-oauth`", "LIMIT REACHED"),
                (403, "You have run out of credits or need a Grok subscription", "NO CREDIT LEFT"), (403, "This account is not allowed", "PLAN REFUSED"), (403, "[WKE=unauthenticated:bad-credentials]", "SIGN-IN ENDED"), (401, "expired", "SIGN-IN ENDED")):
            Fake.status, Fake.say = status, said; ok, how = kit.probe(model, extra); self.assertFalse(ok); self.assertTrue(how.startswith(kind + ":"), (kind, how))

    def test_no_sign_in_says_how_and_a_resting_one_says_limit(self):
        started = self.proxied(status="  [xai     ] xAI Grok OAuth — not logged in"); model, extra, how = self.setup_(use="xai-sign-in")
        self.assertIsNone(model); self.assertTrue(how.startswith("NO SIGN-IN:")); self.assertIn("hermes auth add xai-oauth", how); self.assertEqual(started, [])
        self.proxied(status="  [xai     ] xAI Grok OAuth — not logged in", rows="  #1  me  oauth  rate-limited (59m left)"); self.assertTrue(self.setup_(use="xai-sign-in")[2].startswith("LIMIT REACHED:"))

    def test_the_proxy_is_stopped_and_its_pass_removed(self):
        for before in (False, True):
            self.proxied(before=before); self.setup_(use="xai-sign-in"); p = kit.PROXY; self.assertTrue(kit.listening(p.port))
            kit.proxy_off(); self.assertFalse(kit.listening(p.port)); self.assertEqual((self.root / "proxy_token").exists(), before); self.assertFalse((kit.W / "proxy.json").exists())

    def test_a_key_does_not_follow_a_redirect(self):
        Fake.moved = "/elsewhere"; ok, how = self.probe("anthropic", ANT); self.assertFalse(ok); self.assertEqual(len(SEEN), 1)

    def test_the_question_itself_refuses_a_wrong_key(self):
        ok, how = self.probe("anthropic", XAI); self.assertFalse(ok); self.assertEqual(SEEN, [])

    def test_keys_never_reach_the_log(self):
        self.env("OTHER_API_KEY=plainvalue-without-a-shape\nANTHROPIC_API_KEY=\n"); self.setup_()
        self.assertNotIn("plainvalue", kit.clean_text("x plainvalue-without-a-shape y"))

    def chatgpt(self, script, code=False):
        """An owner's Hermes whose sign-in code is a few lines here; started the way the kit starts the real one."""
        where, state = self.root / "program", self.root / "installs" / "x1"; (where / "hermes_cli").mkdir(parents=True); (where / "agent").mkdir(); (state / "inputs").mkdir(parents=True)
        for f, text in {"hermes_cli/__init__.py": "", "agent/__init__.py": "", "hermes_cli/auth_commands.py": script,
                "hermes_cli/auth.py": "def resolve_codex_runtime_credentials(): return {'api_key': 'x'}", "hermes_cli/codex_models.py": "def get_codex_model_ids(k, base_url=None): return ['gpt-6-sol']",
                "agent/account_usage.py": "from types import SimpleNamespace as N\ndef fetch_account_usage(p): return N(plan='Plus', windows=[N(label='Session', used_percent=12.0, reset_at=None)])",
                "agent/auxiliary_client.py": "from types import SimpleNamespace as N\nclass E(Exception): status_code = %r\ndef call_llm(**k):\n    if %r: raise E(%r)\n    return N(model=k['model'], choices=[N(message=N(content='ready'))])" % (Fake.status, Fake.status >= 400, Fake.say or "")}.items():
            (where / f).write_text(text)
        (state / "inputs" / ".project-root").write_text(str(where)); env = self.root / "venv"; (env / "bin").mkdir(parents=True); (env / "bin" / "python").symlink_to(sys.executable)
        (state / "facts.json").write_text(json.dumps({"packages": {"venv": {"environment": str(env)}}}))
        kit.HOME.mkdir(parents=True, exist_ok=True); (kit.HOME / kit.MARK).write_text("x"); kit.a, kit.ROOT = argparse.Namespace(code=code), self.root
        self.addCleanup(setattr, kit, "PLAN", ""); self.addCleanup(lambda: __import__("shutil").rmtree(kit.HOME, ignore_errors=True))
        return self.setup_(use="chatgpt")

    SIGNS_IN = """import json, os
def auth_add_command(a):
    json.dump({"access_token": "made-up-access-token-1", "asked": [a.provider, a.auth_type, a.browser], "home": os.environ["HERMES_HOME"], "codex": os.environ["CODEX_HOME"],
        "build": os.environ.get("HERMES_DISABLE_LAZY_INSTALLS"), "keys": [k for k in os.environ if k.endswith("_API_KEY")]}, open(os.environ["HERMES_HOME"] + "/auth.json", "w")); print("Open this URL")
"""

    def test_chatgpt_signs_in_for_the_test_home_alone(self):
        os.environ["OPENAI_API_KEY"] = "sk-proj-" + "a1" * 20; model, extra, how = self.chatgpt(self.SIGNS_IN); self.assertEqual((model, extra), ({"provider": "openai-codex", "default": "gpt-6-luna"}, {}), how)
        got = json.loads((kit.HOME / "auth.json").read_text())
        self.assertEqual(got["asked"], ["openai-codex", "oauth", True]); self.assertEqual(got["home"], str(kit.HOME)); self.assertTrue(got["codex"].startswith(str(kit.HOME))); self.assertEqual((got["build"], got["keys"]), ("1", []))
        self.assertFalse((self.root / "auth.json").exists()); self.assertNotIn("made-up-access", kit.clean_text("x made-up-access-token-1")); self.assertIn("adopt_external_logins", (kit.HOME / "config.yaml").read_text())
        ok, said = kit.probe(model, extra); self.assertTrue(ok, said); self.assertIn("Session: 12% used", said)

    def test_chatgpt_with_a_code_and_no_sign_in(self):
        self.chatgpt(self.SIGNS_IN, code=True); self.assertIs(json.loads((kit.HOME / "auth.json").read_text())["asked"][2], False)

    def test_chatgpt_stops_at_once_when_hermes_python_is_not_found(self):
        self.assertIsNone(kit.hermes_python(self.root)); res = kit.in_hermes(self.root, "look"); self.assertFalse(res["ok"]); self.assertIn("couldn't find the Python", res["said"])

    def test_chatgpt_not_signed_in_sends_nothing(self):
        model, extra, how = self.chatgpt("def auth_add_command(a): raise SystemExit('The owner said no')"); self.assertIsNone(model); self.assertTrue(how.startswith("NO SIGN-IN:")); self.assertIn("The owner said no", how); self.assertIn("--code", how)

    def test_chatgpt_limits_and_refusals_read_differently(self):
        for status, said, kind in ((429, "The usage limit has been reached", "LIMIT REACHED"), (400, "The 'x' model is not supported when using Codex with a ChatGPT account.", "WRONG MODEL"), (401, "token invalidated", "SIGN-IN ENDED"), (403, "no", "PLAN REFUSED")):
            Fake.status, Fake.say = status, said; self.root = Path(tempfile.mkdtemp(dir=TMP)); model, extra, _ = self.chatgpt(self.SIGNS_IN)
            ok, how = kit.probe(model, extra); self.assertFalse(ok); self.assertTrue(how.startswith(kind + ":"), (kind, how)); self.assertIn("This account offers: gpt-6-sol", how)

    def test_the_run_leaves_the_last_fifth_of_the_plan(self):
        for used, stops in ((79, False), (80, True), (None, False)):
            with mock.patch.object(kit, "in_hermes", lambda *a, **k: {"usage": [["Session", used, ""], ["Weekly", 3, ""]]}):
                if stops:
                    with self.assertRaises(kit.Stop) as e: kit.plan_check(self.root, "073", ["080"])
                    self.assertIn("80% of the plan's Session limit", str(e.exception)); self.assertIn("080", str(e.exception))
                else: kit.plan_check(self.root, "073", ["080"])
                kit.plan_check(self.root, "080", [])

    def test_cleaning_up_removes_the_sign_in(self):
        self.chatgpt(self.SIGNS_IN); mine = self.root / "auth.json"; mine.write_text("the owner's own")
        with mock.patch.object(kit, "homes", lambda: [kit.HOME]), mock.patch.object(kit, "stop_ours", lambda d: []): self.assertTrue(kit.clean())
        self.assertFalse(kit.HOME.exists()); self.assertEqual(mine.read_text(), "the owner's own")


if __name__ == "__main__":
    unittest.main(verbosity=1)
