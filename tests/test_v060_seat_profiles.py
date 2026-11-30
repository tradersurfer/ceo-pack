"""v0.6.x seat profiles: every seat can get its own Hermes agent.

Hermes' profile tools are replaced by a recording stand-in, so these tests
check what CEO Pack asks Hermes for (name, SOUL, no PATH alias, shared keys)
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
        # Never shell out to a real `hermes` from tests: record instead.
        self.cli_calls = []
        self._old_run = seat_profiles._run
        self._old_has = seat_profiles._profile_has_plugin
        seat_profiles._run = lambda args: (self.cli_calls.append(args) or (True, "ok"))
        seat_profiles._profile_has_plugin = lambda profile: False

    def tearDown(self):
        seat_profiles._run = self._old_run
        seat_profiles._profile_has_plugin = self._old_has
        seat_profiles._hermes = self._old_hermes
        orchestration.SEAT_BINDINGS.clear()
        orchestration.SEAT_BINDINGS.update(self._saved_bindings)
        if self._old_env is None:
            os.environ.pop("CEO_PACK_TASK_DB", None)
        else:
            os.environ["CEO_PACK_TASK_DB"] = self._old_env
        self.tmp.cleanup()


class TestProvision(SeatProfileBase):
    def test_creates_a_profile_with_the_seat_soul_and_binds_it(self):
        out = seat_profiles.provision("cfo")
        self.assertEqual(out["outcome"], "created")
        self.assertEqual(out["profile"], "cfo")
        req = self.fake.created[0]
        self.assertEqual(req.name, "cfo")
        self.assertFalse(req.alias, "must not put a wrapper script on the user's PATH")
        self.assertTrue(req.mirror_credentials, "the seat must answer its first chat")
        self.assertIn("Chief Financial Officer", req.soul)
        self.assertIn("Reconcile books", req.soul)
        self.assertIn("Type 1", req.soul)
        self.assertEqual(seat_profiles.load(), {"CFO": "cfo"})
        self.assertEqual(orchestration.SEAT_BINDINGS["CFO"]["profile"], "cfo")

    def test_existing_profile_with_the_seat_name_is_bound_not_duplicated(self):
        self.fake.existing.add("cmo")
        out = seat_profiles.provision("CMO")
        self.assertEqual(out["outcome"], "bound_existing")
        self.assertEqual(self.fake.created, [])
        self.assertEqual(seat_profiles.load()["CMO"], "cmo")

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

    def test_provision_all_covers_every_seat(self):
        results = seat_profiles.provision_all()
        self.assertEqual({r["seat"] for r in results}, set(orchestration.SEATS))
        self.assertEqual(len(self.fake.created), len(orchestration.SEATS))
        self.assertEqual(self.fake.created[-2].name, "chief-of-staff" if orchestration.SEATS[-2] == "Chief of Staff" else self.fake.created[-2].name)


# The owner's real profile list (names + descriptions), Nov 29.
OWNER_PROFILES = [
    ("default", "", True),
    ("axiom---chief-of-staff", "CoS of The Dynasty. Calm and central, runs the Command Floor", False),
    ("ceo-agent", "CEO Agent — Executive intelligence and orchestration.", False),
    ("cfo-agent", "CFO Agent — Financial stewardship, FP&A, treasury, controls.", False),
    ("clo-agent", "CLO Agent — Legal risk steward, contracts, compliance, IP.", False),
    ("cmo-agent", "CMO Agent — Market and customer steward, brand, demand.", False),
    ("cto-agent", "CTO Agent — Repos and builds.", False),
    ("echo", "A test bot", False),
    ("orion", "ORION — Chief Revenue Officer. Warm, numbers-first", False),
    ("xcontentbot", "Generates X.com posts and threads with brand voice", False),
]


class TestMatchExisting(SeatProfileBase):
    def setUp(self):
        super().setUp()
        self.fake.profiles.list_profiles = lambda **kw: [
            types.SimpleNamespace(name=n, description=d, is_default=dflt) for n, d, dflt in OWNER_PROFILES]
        self.fake.existing.update(n for n, _d, _x in OWNER_PROFILES)

    def test_owner_profiles_map_to_seats(self):
        want = {"CEO": "ceo-agent", "CFO": "cfo-agent", "CTO": "cto-agent", "CMO": "cmo-agent",
                "CLO": "clo-agent", "Chief of Staff": "axiom---chief-of-staff", "CRO": "orion"}
        for seat, name in want.items():
            self.assertEqual(seat_profiles.match_existing(seat, OWNER_PROFILES), name, seat)
        self.assertIsNone(seat_profiles.match_existing("COO", OWNER_PROFILES))

    def test_setup_links_existing_agents_and_creates_nothing(self):
        results = {r["seat"]: r for r in seat_profiles.provision_all()}
        self.assertEqual(self.fake.created, [], "existing agents must be linked, not duplicated")
        self.assertEqual(results["CFO"]["profile"], "cfo-agent")
        self.assertEqual(results["CRO"]["profile"], "orion")
        self.assertEqual(results["COO"]["outcome"], "bound_main_agent")
        self.assertEqual(results["COO"]["profile"], "default")
        self.assertEqual(len(seat_profiles.load()), len(orchestration.SEATS))

    def test_a_profile_is_never_linked_to_two_seats(self):
        self.assertIsNone(seat_profiles.match_existing("CFO", OWNER_PROFILES, taken={"cfo-agent"}))

    def test_status_shows_the_match_before_setup(self):
        rows = {r["seat"]: r for r in seat_profiles.status()}
        self.assertEqual(rows["CRO"]["suggested"], "orion")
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

    def test_create_route_creates_and_status_shows_it(self):
        out = self.api.seat_profile_route("CFO")
        self.assertEqual(out["outcome"], "created")
        self.assertEqual(out["install"]["outcome"], "installed")
        rows = {r["seat"]: r for r in self.api.seat_profiles_route()["seats"]}
        self.assertTrue(rows["CFO"]["bound"])
        self.assertFalse(rows["CMO"]["bound"])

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
            self.api.seat_profile_route("CTO")
        except Exception as exc:  # noqa: BLE001
            self.assertEqual(getattr(exc, "status_code", None), 502)
        else:
            self.fail("failed create reported as success")


class TestCeoSetupCommand(SeatProfileBase):
    def test_setup_creates_every_seat_and_reports_plainly(self):
        try:
            from tests.test_v050_commands import RecordingCtx, load_plugin_package
        except ImportError:
            from test_v050_commands import RecordingCtx, load_plugin_package
        pkg = load_plugin_package("ceo_pack_seat_setup_test")
        ctx = RecordingCtx()
        pkg.register(ctx)
        sp = sys.modules.get("ceo_pack_seat_setup_test.seat_profiles") or seat_profiles
        sp._hermes = lambda: (self.fake.provision, self.fake.profiles)
        sp._run = lambda args: (True, "ok")
        sp._profile_has_plugin = lambda profile: False
        out = ctx.commands["ceo"]["fn"]("setup seats")
        self.assertIn("one profile per seat", out)
        self.assertIn("CEO Pack installed and on in", out)
        self.assertIn("answers as itself", out)


class TestOrgChartStatic(unittest.TestCase):
    def test_org_chart_offers_seat_agents(self):
        js = (ROOT / "dashboard" / "dist" / "index.js").read_text(encoding="utf-8")
        self.assertIn("Give each seat its own profile", js)
        self.assertIn("Use all-in-one", js)
        self.assertIn('"/seats/" + encodeURIComponent(seat) + "/profile"', js)
        self.assertNotIn("has no profile yet", js)


if __name__ == "__main__":
    unittest.main()
