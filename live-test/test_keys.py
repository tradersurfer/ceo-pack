"""Key handling in the live test, with made-up keys and a pretend provider on this computer.  python test_keys.py"""
import importlib.util, json, os, sys, tempfile, threading, unittest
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

    def test_an_xai_sign_in_goes_through_hermes_own_proxy_only_when_asked_for(self):
        started = []
        class P:
            def __init__(s, args, **k): started.append(args); (self.root / "proxy_token").write_text("local-pass-1234")
            def poll(s): return None
            def terminate(s): pass
        with mock.patch.object(kit.subprocess, "Popen", P), mock.patch.object(kit.time, "sleep", lambda n: None):
            self.env("ANTHROPIC_API_KEY=\n"); self.assertIsNone(self.setup_()[0]); self.assertEqual(started, [])
            model, extra, how = self.setup_(use="xai-sign-in")
        self.assertEqual((model["provider"], model["default"], model["base_url"], extra), ("custom", "grok-4.6", "http://127.0.0.1:8747/v1", {})); self.assertEqual(started[0][1:5], ["proxy", "start", "--provider", "xai"])

    def test_the_sign_in_is_asked_the_way_hermes_asks_it(self):
        srv = HTTPServer(("127.0.0.1", 0), Fake); threading.Thread(target=srv.serve_forever, daemon=True).start(); self.addCleanup(srv.server_close); self.addCleanup(srv.shutdown)
        ok, how = kit.probe({"provider": "custom", "default": "grok-4.6", "base_url": "http://127.0.0.1:%d/v1" % srv.server_port, "api_key": "local", "api_mode": "codex_responses"}, {})
        self.assertTrue(ok, how); self.assertEqual(SEEN, [("/v1/responses", None, "Bearer local")])

    def test_a_key_does_not_follow_a_redirect(self):
        Fake.moved = "/elsewhere"; ok, how = self.probe("anthropic", ANT); self.assertFalse(ok); self.assertEqual(len(SEEN), 1)

    def test_the_question_itself_refuses_a_wrong_key(self):
        ok, how = self.probe("anthropic", XAI); self.assertFalse(ok); self.assertEqual(SEEN, [])

    def test_keys_never_reach_the_log(self):
        self.env("OTHER_API_KEY=plainvalue-without-a-shape\nANTHROPIC_API_KEY=\n"); self.setup_()
        self.assertNotIn("plainvalue", kit.clean_text("x plainvalue-without-a-shape y"))


if __name__ == "__main__":
    unittest.main(verbosity=1)
