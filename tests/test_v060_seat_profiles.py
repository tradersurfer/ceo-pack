"""v0.6.x seat profiles: every seat can get its own Hermes agent.

Hermes' profile tools are replaced by a recording stand-in, so these tests
check what CEO Pack asks Hermes for (name, SOUL, no PATH alias; no keys
unless the owner opts in; never logins)
and how bindings persist and reach the roster, without creating real
profiles.
"""
import importlib.util
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import org_state  # noqa: E402
import orchestration  # noqa: E402
import seat_profiles  # noqa: E402
import tasks as tasks_mod  # noqa: E402


class FakeHermes:
    """Stand-in for hermes_cli.profiles + hermes_cli.profile_provision."""

    def __init__(self, existing=()):
        self.existing = set(existing)
        self.created = []
        self.fail = None

        fake = self

        class ProfileCreateRequest:
            def __init__(self, **kw):
                self.__dict__.update(kw)

        class Result:
            warnings = []

        def provision_profile(request):
            if fake.fail:
                raise ValueError(fake.fail)
            fake.created.append(request)
            fake.existing.add(request.name)
            return Result()

        self.provision = types.SimpleNamespace(
            ProfileCreateRequest=ProfileCreateRequest, provision_profile=provision_profile)
        self.profiles = types.SimpleNamespace(profile_exists=lambda name: name in fake.existing)


class SeatProfileBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "seats.db")
        self._old_env = os.environ.get("CEO_PACK_TASK_DB")
        os.environ["CEO_PACK_TASK_DB"] = self.db
        self._saved_bindings = dict(orchestration.SEAT_BINDINGS)
        orchestration.SEAT_BINDINGS.clear()
        self.fake = FakeHermes()
        self._old_hermes = seat_profiles._hermes
        seat_profiles._hermes = lambda: (self.fake.provision, self.fake.profiles)

    def tearDown(self):
        seat_profiles._hermes = self._old_hermes
        orchestration.SEAT_BINDINGS.clear()
        orchestration.SEAT_BINDINGS.update(self._saved_bindings)
        if self._old_env is None:
            os.environ.pop("CEO_PACK_TASK_DB", None)
        else:
            os.environ["CEO_PACK_TASK_DB"] = self._old_env
        self.tmp.cleanup()


class TestProvision(SeatProfileBase):
    def test_creates_a_profile_with_the_seat_soul_and_copies_nothing_by_default(self):
        out = seat_profiles.provision("cfo")
        self.assertEqual(out["outcome"], "created")
        self.assertEqual(out["profile"], "cfo")
        self.assertFalse(out["shared_keys"])
        self.assertIn("no API keys or model yet", out["next"])
        req = self.fake.created[0]
        self.assertEqual(req.name, "cfo")
        self.assertFalse(req.alias, "must not put a wrapper script on the user's PATH")
        self.assertFalse(req.mirror_credentials, "no keys, model or logins unless the owner opts in")
        self.assertTrue(req.share_auth, "auth.json (OAuth logins) is never copied")
        self.assertIn("Chief Financial Officer", req.soul)
        self.assertIn("Reconcile books", req.soul)
        self.assertIn("Type 1", req.soul)
        self.assertEqual(seat_profiles.load(), {"CFO": "cfo"})
        self.assertEqual(orchestration.SEAT_BINDINGS["CFO"]["profile"], "cfo")

    def test_share_keys_is_an_explicit_opt_in_from_the_main_profile(self):
        old = seat_profiles._launch_is_root
        try:
            seat_profiles._launch_is_root = lambda: True
            out = seat_profiles.provision("CMO", share_keys=True)
            self.assertEqual(out["outcome"], "created")
            self.assertTrue(out["shared_keys"])
            req = self.fake.created[-1]
            self.assertTrue(req.mirror_credentials)
            self.assertTrue(req.share_auth, "keys yes, logins never: auth.json stays with the root")
            seat_profiles._launch_is_root = lambda: False
            out = seat_profiles.provision("CLO", share_keys=True)
            self.assertEqual(out["outcome"], "error")
            self.assertIn("main Hermes profile", out["error"])
            self.assertNotIn("CLO", seat_profiles.load())
        finally:
            seat_profiles._launch_is_root = old

    def test_existing_profile_with_the_seat_name_is_never_overwritten(self):
        self.fake.existing.add("cmo")
        out = seat_profiles.provision("CMO")
        self.assertEqual(out["outcome"], "error")
        self.assertIn("Link it instead", out["error"])
        self.assertEqual(self.fake.created, [])

    def test_bound_seat_is_left_alone(self):
        seat_profiles.provision("CFO")
        again = seat_profiles.provision("CFO")
        self.assertEqual(again["outcome"], "already_bound")
        self.assertEqual(len(self.fake.created), 1)

    def test_failure_is_reported_and_nothing_is_bound(self):
        self.fake.fail = "disk full"
        out = seat_profiles.provision("CTO")
        self.assertEqual(out["outcome"], "error")
        self.assertIn("disk full", out["error"])
        self.assertEqual(seat_profiles.load(), {})

    def test_outside_hermes_it_says_so(self):
        seat_profiles._hermes = lambda: None
        out = seat_profiles.provision("CFO")
        self.assertEqual(out["outcome"], "error")
        self.assertIn("inside Hermes", out["error"])

    def test_link_never_creates(self):
        self.fake.profiles.list_profiles = lambda **kw: []
        results = seat_profiles.link_all()
        self.assertEqual({r["seat"] for r in results}, set(orchestration.SEATS))
        self.assertEqual(self.fake.created, [])
        self.assertTrue(all(r["outcome"] == "needs_choice" for r in results))
        self.assertEqual(seat_profiles.load(), {})


# The owner's real profile list (names + descriptions), Nov 29.
SAMPLE_PROFILES = [
    ("default", "", True),
    ("ops-helper---chief-of-staff", "CoS of Example Co. Calm and central, runs the team", False),
    ("ceo-agent", "CEO Agent — Executive intelligence and orchestration.", False),
    ("cfo-agent", "CFO Agent — Financial stewardship, FP&A, treasury, controls.", False),
    ("clo-agent", "CLO Agent — Legal risk steward, contracts, compliance, IP.", False),
    ("cmo-agent", "CMO Agent — Market and customer steward, brand, demand.", False),
    ("cto-agent", "CTO Agent — Repos and builds.", False),
    ("echo", "A test bot", False),
    ("sales-bot", "Sales Bot — Chief Revenue Officer. Warm, numbers-first", False),
    ("social-poster", "Writes social posts and threads in a brand voice", False),
]


class TestMatchExisting(SeatProfileBase):
    def setUp(self):
        super().setUp()
        self.fake.profiles.list_profiles = lambda **kw: [
            types.SimpleNamespace(name=n, description=d, is_default=dflt) for n, d, dflt in SAMPLE_PROFILES]
        self.fake.existing.update(n for n, _d, _x in SAMPLE_PROFILES)

    def test_owner_profiles_map_to_seats(self):
        want = {"CEO": "ceo-agent", "CFO": "cfo-agent", "CTO": "cto-agent", "CMO": "cmo-agent",
                "CLO": "clo-agent", "Chief of Staff": "ops-helper---chief-of-staff", "CRO": "sales-bot"}
        for seat, name in want.items():
            self.assertEqual(seat_profiles.match_existing(seat, SAMPLE_PROFILES), name, seat)
        self.assertIsNone(seat_profiles.match_existing("COO", SAMPLE_PROFILES))

    def test_setup_links_existing_agents_and_creates_nothing(self):
        results = {r["seat"]: r for r in seat_profiles.link_all()}
        self.assertEqual(self.fake.created, [], "existing agents must be linked, not duplicated")
        self.assertEqual(results["CFO"]["profile"], "cfo-agent")
        self.assertEqual(results["CRO"]["profile"], "sales-bot")
        self.assertEqual(results["COO"]["outcome"], "bound_main_agent")
        self.assertEqual(results["COO"]["profile"], "default")
        self.assertEqual(len(seat_profiles.load()), len(orchestration.SEATS))

    def test_a_profile_is_never_linked_to_two_seats(self):
        self.assertIsNone(seat_profiles.match_existing("CFO", SAMPLE_PROFILES, taken={"cfo-agent"}))

    def test_status_shows_the_match_before_setup(self):
        rows = {r["seat"]: r for r in seat_profiles.status()}
        self.assertEqual(rows["CRO"]["suggested"], "sales-bot")
        self.assertTrue(rows["CRO"]["matches_existing"])
        self.assertFalse(rows["CRO"]["bound"])


class TestBindingsReachTheRoster(SeatProfileBase):
    def test_saved_bindings_overlay_every_roster_read(self):
        seat_profiles.save({"CRO": "cro"})
        view = orchestration.get_roster_view()
        cro = next(s for s in view["seats"] if s["seat"] == "CRO")
        self.assertTrue(cro["bound"])
        self.assertEqual(cro["profile"], "cro")

    def test_corrupt_file_means_no_bindings(self):
        seat_profiles.bindings_path().parent.mkdir(parents=True, exist_ok=True)
        seat_profiles.bindings_path().write_text("{not json", encoding="utf-8")
        self.assertEqual(seat_profiles.load(), {})

    def test_bad_names_are_refused(self):
        ok, err = seat_profiles.bind("CFO", "Bad Name!")
        self.assertFalse(ok)
        self.assertIn("lowercase", err)


def _load_api():
    spec = importlib.util.spec_from_file_location(
        "ceo_pack_dashboard_api_seats", ROOT / "dashboard" / "plugin_api.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["ceo_pack_dashboard_api_seats"] = mod
    spec.loader.exec_module(mod)
    return mod


class TestSeatRoutes(SeatProfileBase):
    def setUp(self):
        super().setUp()
        self.api = _load_api()
        self.api._seats = seat_profiles
        self.api._org = org_state
        org_state.set_mode("seats")

    def test_create_route_needs_an_explicit_create(self):
        self.fake.profiles.list_profiles = lambda **kw: []
        out = self.api.seat_profile_route("CFO")
        self.assertEqual(out["outcome"], "needs_choice", "no body links only, it never creates")
        self.assertEqual(self.fake.created, [])
        out = self.api.seat_profile_route("CFO", body={"create": True})
        self.assertEqual(out["outcome"], "created")
        self.assertFalse(self.fake.created[-1].mirror_credentials)
        self.assertNotIn("install", out, "CEO Pack never installs itself into other profiles")
        rows = {r["seat"]: r for r in self.api.seat_profiles_route()["seats"]}
        self.assertTrue(rows["CFO"]["bound"])
        self.assertFalse(rows["CMO"]["bound"])

    def test_share_keys_must_be_exactly_true(self):
        old = seat_profiles._launch_is_root
        seat_profiles._launch_is_root = lambda: True
        try:
            self.api.seat_profile_route("CMO", body={"create": True, "share_keys": "yes"})
            self.assertFalse(self.fake.created[-1].mirror_credentials)
            self.api.seat_profile_route("CLO", body={"create": True, "share_keys": True})
            self.assertTrue(self.fake.created[-1].mirror_credentials)
        finally:
            seat_profiles._launch_is_root = old

    def test_bind_route_binds_an_existing_profile(self):
        out = self.api.seat_profile_route("CLO", body={"profile": "legal-team"})
        self.assertEqual(out["outcome"], "bound")
        self.assertEqual(seat_profiles.load()["CLO"], "legal-team")

    def test_route_errors_are_visible(self):
        try:
            self.api.seat_profile_route("Nobody")
        except Exception as exc:  # noqa: BLE001
            self.assertEqual(getattr(exc, "status_code", None), 400)
        else:
            self.fail("unknown seat accepted")
        self.fake.fail = "boom"
        try:
            self.api.seat_profile_route("CTO", body={"create": True})
        except Exception as exc:  # noqa: BLE001
            self.assertEqual(getattr(exc, "status_code", None), 502)
        else:
            self.fail("failed create reported as success")


class TestCeoSetupCommand(SeatProfileBase):
    def _setup(self, answers=None):
        try:
            from tests.test_v050_commands import RecordingCtx, load_plugin_package
        except ImportError:
            from test_v050_commands import RecordingCtx, load_plugin_package
        pkg = load_plugin_package("ceo_pack_seat_setup_test_%d" % id(self))
        ctx = RecordingCtx()
        if answers is not None:
            ctx.ask_choice = lambda question, choices: answers(question, choices)
        pkg.register(ctx)
        sp = sys.modules.get(pkg.__name__ + ".seat_profiles") or seat_profiles
        sp._hermes = lambda: (self.fake.provision, self.fake.profiles)
        self.fake.profiles.list_profiles = lambda **kw: [types.SimpleNamespace(name="default", description="", is_default=True)]
        return ctx, sp

    def test_no_answer_leaves_seats_unbound_and_creates_nothing(self):
        ctx, sp = self._setup()
        out = ctx.commands["ceo"]["fn"]("setup seats")
        self.assertEqual(self.fake.created, [], "no choice back: nothing is created")
        self.assertIn("Still open", out)
        self.assertIn("Give it an agent", out)
        self.assertEqual(set(sp.load()), {"COO"}, "only the main agent's own seat is linked")
        self.assertNotIn("PowerShell", out)

    def test_create_asks_about_keys_and_never_shares_without_a_yes(self):
        asked = []

        def answers(question, choices):
            asked.append(question)
            if question.startswith("Which agent should be your CFO"):
                return "__new__"
            if "API keys" in question:
                return "none"
            return None
        ctx, sp = self._setup(answers)
        out = ctx.commands["ceo"]["fn"]("setup seats")
        self.assertTrue(any("API keys" in q and "never gets your logins" in q for q in asked))
        self.assertEqual([r.name for r in self.fake.created], ["cfo"])
        self.assertFalse(self.fake.created[0].mirror_credentials)
        self.assertIn("CFO → cfo (new, no keys yet)", out)


class TestOrgChartStatic(unittest.TestCase):
    def test_org_chart_offers_seat_agents(self):
        js = (ROOT / "dashboard" / "dist" / "index.js").read_text(encoding="utf-8")
        self.assertIn("Every job gets its own agent", js)
        self.assertIn("One agent does every job", js)
        self.assertIn('"/seats/" + encodeURIComponent(seat) + "/profile"', js)
        self.assertNotIn("has no profile yet", js)
        self.assertIn("function TeamConnect", js)
        self.assertIn('"Get connected · Prepare your team"', js)
        self.assertNotIn('postJSON("/seats/install"', js)      # the page never installs anything
        self.assertNotIn('"Add anyway"', js)
        self.assertIn('"Copy commands"', js)                   # Hermes' own commands, run by the owner
        self.assertIn('"Check again"', js)
        self.assertIn("function SeatAgentCard", js)            # create is its own explicit step
        self.assertIn("create: true, share_keys: !!shareKeys", js)
        self.assertIn("Never my logins.", js)
        self.assertIn('"aria-label": "Close"', js)             # the card can be closed


if __name__ == "__main__":
    unittest.main()
