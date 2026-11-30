"""v0.6.0: chat reaches the task registry, and the chat bar contract.

A message the owner sends a seat from the chat bar opens one task per chat
session (assigned to the seat, then running). Later turns are history
events on that task, which is what lights the seat's Live dot. Every
assertion reads the registry directly.
"""
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_api():
    spec = importlib.util.spec_from_file_location(
        "ceo_pack_dashboard_api", ROOT / "dashboard" / "plugin_api.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["ceo_pack_dashboard_api"] = mod
    spec.loader.exec_module(mod)
    return mod


api = _load_api()
sys.path.insert(0, str(ROOT))
import tasks as tasks_mod  # noqa: E402

INDEX_JS = ROOT / "dashboard" / "dist" / "index.js"
STYLE_CSS = ROOT / "dashboard" / "dist" / "style.css"


def _err_of(fn):
    try:
        fn()
    except Exception as exc:  # noqa: BLE001 -- the test asserts on the error
        return getattr(exc, "status_code", None), getattr(exc, "detail", None)
    return None, None


class ChatRegistryBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "chat.db")
        self._old_env = os.environ.get("CEO_PACK_TASK_DB")
        os.environ["CEO_PACK_TASK_DB"] = self.db
        tasks_mod.init_db(self.db)
        api._DB_READY = False

    def tearDown(self):
        if self._old_env is None:
            os.environ.pop("CEO_PACK_TASK_DB", None)
        else:
            os.environ["CEO_PACK_TASK_DB"] = self._old_env
        self.tmp.cleanup()

    def history_notes(self, task_id):
        return [h["note"] for h in tasks_mod.get_task_history(task_id, db_path=self.db)]


class TestRecordChatTurn(ChatRegistryBase):
    def test_first_message_opens_a_running_task_for_the_seat(self):
        task = tasks_mod.record_chat_turn("CFO", "s-1", "Close out Q4 books", db_path=self.db)
        row = tasks_mod.get_task(task["id"], db_path=self.db)
        self.assertEqual(row["seat"], "CFO")
        self.assertEqual(row["owner"], "CFO")
        self.assertEqual(row["status"], "running")
        self.assertEqual(row["title"], "Close out Q4 books")
        self.assertEqual(row["task_key"], "chat:s-1")
        self.assertEqual(row["metadata"]["source"], "chat")
        self.assertIsNotNone(tasks_mod.get_task_run(row["run_id"], db_path=self.db))
        statuses = [h["to_status"] for h in tasks_mod.get_task_history(row["id"], db_path=self.db)]
        self.assertEqual(statuses[:3], ["proposed", "assigned", "running"])

    def test_long_message_title_is_trimmed(self):
        task = tasks_mod.record_chat_turn("CFO", "s-long", "word " * 60, db_path=self.db)
        self.assertLessEqual(len(task["title"]), tasks_mod.CHAT_TITLE_MAX)
        self.assertTrue(task["title"].endswith("…"))

    def test_later_turns_log_activity_without_a_new_task(self):
        first = tasks_mod.record_chat_turn("CFO", "s-2", "Start", db_path=self.db)
        again = tasks_mod.record_chat_turn("CFO", "s-2", "And another thing", db_path=self.db)
        tasks_mod.record_chat_turn("CFO", "s-2", "", phase="done", db_path=self.db)
        self.assertEqual(first["id"], again["id"])
        self.assertEqual(len(tasks_mod.get_tasks_by_seat("CFO", db_path=self.db)), 1)
        notes = self.history_notes(first["id"])
        self.assertIn("Owner sent a message", notes)
        self.assertIn("Agent replied", notes)

    def test_reply_without_an_opening_message_creates_nothing(self):
        self.assertIsNone(tasks_mod.record_chat_turn("CFO", "s-x", "", phase="done", db_path=self.db))
        self.assertEqual(tasks_mod.get_tasks_by_seat("CFO", db_path=self.db), [])

    def test_finished_task_is_not_reopened_but_activity_is_logged(self):
        task = tasks_mod.record_chat_turn("CMO", "s-3", "Draft the launch post", db_path=self.db)
        self.assertTrue(tasks_mod.complete_task(task["id"], db_path=self.db))
        tasks_mod.record_chat_turn("CMO", "s-3", "Thanks", db_path=self.db)
        row = tasks_mod.get_task(task["id"], db_path=self.db)
        self.assertEqual(row["status"], "completed")
        self.assertEqual(self.history_notes(task["id"])[-1], "Owner sent a message")

    def test_blocked_task_resumes_when_the_owner_writes(self):
        task = tasks_mod.record_chat_turn("COO", "s-4", "Vendor review", db_path=self.db)
        self.assertTrue(tasks_mod.update_task_status(task["id"], "blocked", db_path=self.db))
        tasks_mod.record_chat_turn("COO", "s-4", "Here's the contract", db_path=self.db)
        self.assertEqual(tasks_mod.get_task(task["id"], db_path=self.db)["status"], "running")

    def test_chat_lights_the_seat_activity_the_live_dot_reads(self):
        self.assertNotIn("CFO", tasks_mod.get_seat_last_activity(db_path=self.db))
        tasks_mod.record_chat_turn("CFO", "s-5", "Hello", db_path=self.db)
        self.assertIn("CFO", tasks_mod.get_seat_last_activity(db_path=self.db))

    def test_bad_phase_and_missing_ids_are_refused(self):
        with self.assertRaises(ValueError):
            tasks_mod.record_chat_turn("CFO", "s-6", "x", phase="later", db_path=self.db)
        with self.assertRaises(ValueError):
            tasks_mod.record_chat_turn("CFO", "", "x", db_path=self.db)


class TestChatTurnRoute(ChatRegistryBase):
    def test_happy_path_returns_the_running_task(self):
        out = api.chat_turn_route(body={"seat": "cfo", "session_id": "r-1", "text": "Budget check"})
        self.assertEqual(out["status"], "success")
        self.assertEqual(out["task"]["seat"], "CFO")
        self.assertEqual(out["task"]["status"], "running")
        self.assertEqual(tasks_mod.get_task(out["task"]["task_id"])["status"], "running")

    def test_refusals_are_visible(self):
        for body in ({"seat": "Nobody", "session_id": "r-2", "text": "x"},
                     {"seat": "CFO", "session_id": "r-2", "text": "   "},
                     {"seat": "CFO", "session_id": "r-2", "text": "x", "phase": "later"},
                     {"seat": "CFO", "text": "x"}):
            code, _detail = _err_of(lambda: api.chat_turn_route(body=body))
            self.assertEqual(code, 400, body)

    def test_create_task_without_a_run_opens_one(self):
        out = api.create_task_route(body={"seat": "CFO", "title": "Pay vendors"})
        row = tasks_mod.get_task(out["task_id"])
        run = tasks_mod.get_task_run(row["run_id"])
        self.assertIsNotNone(run)
        self.assertEqual(run["goal"], "Pay vendors")


class TestStartRoute(ChatRegistryBase):
    def _assigned_task(self):
        out = api.create_task_route(body={"seat": "CFO", "title": "Q4 closeout"})
        api.assign_task_route(out["task_id"], body={"owner": "CFO"})
        return out["task_id"]

    def test_assigned_task_starts_then_completes(self):
        tid = self._assigned_task()
        self.assertEqual(api.start_task_route(tid)["status"], "running")
        self.assertEqual(tasks_mod.get_task(tid)["status"], "running")
        api.complete_task_route(tid)
        self.assertEqual(tasks_mod.get_task(tid)["status"], "completed")

    def test_start_refusals_are_visible(self):
        tid = self._assigned_task()
        api.start_task_route(tid)
        code, _ = _err_of(lambda: api.start_task_route(tid))
        self.assertEqual(code, 409)
        fresh = api.create_task_route(body={"seat": "CFO", "title": "Not assigned"})["task_id"]
        code, detail = _err_of(lambda: api.start_task_route(fresh))
        self.assertEqual(code, 409)
        self.assertIn("Assign it", detail)


class TestTaskCreateToolRunOptional(ChatRegistryBase):
    def test_tool_without_a_run_opens_one(self):
        import json
        import tools as tools_mod
        out = json.loads(tools_mod.ceo_task_create({"seat": "CFO", "title": "Pay vendors"}))
        self.assertEqual(out.get("status"), "success", out)
        run = tasks_mod.get_task_run(out["run_id"])
        self.assertIsNotNone(run)
        self.assertEqual(run["goal"], "Pay vendors")

    def test_tool_with_an_unknown_run_is_refused(self):
        import json
        import tools as tools_mod
        out = json.loads(tools_mod.ceo_task_create({"seat": "CFO", "title": "x", "run_id": "nope"}))
        self.assertNotEqual(out.get("status"), "success", out)
        self.assertIn("Unknown run_id", json.dumps(out))


class TestChatBarStatic(unittest.TestCase):
    """Guards on the shipped bundle: no silent send, turns reach the
    registry, and the bar is a bottom strip tied to the selected seat."""

    def setUp(self):
        self.js = INDEX_JS.read_text(encoding="utf-8")
        self.css = STYLE_CSS.read_text(encoding="utf-8")

    def test_send_never_fails_silently(self):
        body = self.js[self.js.index("function chatSend("):self.js.index("function chatResumeSession(")]
        self.assertNotIn('chatStore.conn !== "open") return;', body)
        self.assertIn("Waiting for Hermes", body)
        self.assertNotIn('"Hermes is busy — retry"', self.js)

    def test_turns_are_mirrored_to_the_registry(self):
        self.assertIn('postJSON("/chat/turn"', self.js)
        self.assertIn('chatRecordTurn(seat, params.session_id, text, "submit")', self.js)
        self.assertIn('"done")', self.js)

    def test_bar_is_a_bottom_strip_following_the_selected_seat(self):
        self.assertIn('"ceo-chatbar"', self.js)
        self.assertIn("selectedSeat: selectedSeat", self.js)
        self.assertIn(".ceo-chatbar {", self.css)
        self.assertIn("aspect-ratio: 4 / 1", self.css)

    def test_bar_reconnects_and_sends_what_was_queued(self):
        self.assertIn("CHAT_RECONNECT_MS", self.js)
        self.assertIn('addEventListener("online"', self.js)
        self.assertIn("c.failedOffline && c.failedSend", self.js)

    def test_replies_render_bold_and_inline_code(self):
        self.assertIn("function renderChatInline", self.js)
        self.assertIn('h("strong"', self.js)

    def test_start_buttons_exist_on_both_surfaces(self):
        desktop = (ROOT / "desktop" / "plugin.js").read_text(encoding="utf-8")
        self.assertIn('/start", {}', self.js)
        self.assertIn(self.js, desktop)  # Desktop runs the same page

    def test_run_is_optional_in_the_create_form(self):
        self.assertIn("New run (automatic)", self.js)
        self.assertNotIn("No runs yet — create one from chat", self.js)


if __name__ == "__main__":
    unittest.main()
