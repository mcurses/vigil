"""Unit and integration tests. launchctl is replaced by a fake that records calls, so nothing is installed."""

from __future__ import annotations

import datetime as dt
import json
import os
import plistlib
import stat
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

from vigil import apply as applymod, launchd, runner, state, status as statusmod
from vigil.jobfile import JobFileError, load
from vigil.schedule import Schedule, ScheduleError, parse_duration

TZ = dt.timezone(dt.timedelta(hours=1))


def t(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s).replace(tzinfo=TZ)


class DurationTests(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(parse_duration("30s"), 30)
        self.assertEqual(parse_duration("5m"), 300)
        self.assertEqual(parse_duration("1h30m"), 5400)
        self.assertEqual(parse_duration(42), 42)
        for bad in ("5", "m", "5x", "", "1h 3", 0, True):
            with self.assertRaises(ScheduleError, msg=bad):
                parse_duration(bad)


class ScheduleTests(unittest.TestCase):
    def test_exactly_one_schedule(self):
        with self.assertRaises(ScheduleError):
            Schedule.from_job({})
        with self.assertRaises(ScheduleError):
            Schedule.from_job({"every": "5m", "at": "07:30"})

    def test_every_late(self):
        s = Schedule.from_job({"every": "5m"})
        applied = t("2026-11-03T10:00:00")
        grace = s.default_grace(120)  # 120 + 60
        self.assertEqual(grace, 180)
        self.assertIsNone(s.late_since(t("2026-11-03T10:07:00"), None, applied, grace))
        self.assertEqual(s.late_since(t("2026-11-03T10:09:00"), None, applied, grace), t("2026-11-03T10:08:00"))
        self.assertIsNone(s.late_since(t("2026-11-03T10:09:00"), t("2026-11-03T10:05:10"), applied, grace))

    def test_calendar_late(self):
        s = Schedule.from_job({"at": "07:30"})
        applied = t("2026-11-01T12:00:00")
        grace = 300
        # due 07:30 today, grace runs until 07:35
        self.assertIsNone(s.late_since(t("2026-11-03T07:34:00"), t("2026-11-02T07:31:00"), applied, grace))
        self.assertEqual(s.late_since(t("2026-11-03T07:40:00"), t("2026-11-02T07:31:00"), applied, grace),
                         t("2026-11-03T07:35:00"))
        self.assertIsNone(s.late_since(t("2026-11-03T07:40:00"), t("2026-11-03T07:31:00"), applied, grace))
        # applied after the last due time: not late
        self.assertIsNone(s.late_since(t("2026-11-03T08:00:00"), None, t("2026-11-03T07:50:00"), grace))

    def test_weekday_next_and_prev(self):
        s = Schedule.from_job({"calendar": {"weekday": 1, "hour": 9, "minute": 0}})  # Mondays 09:00
        now = t("2026-11-03T12:00:00")  # a Tuesday
        self.assertEqual(s.next_run(now, None, None), t("2026-11-09T09:00:00"))
        self.assertEqual(s.last_due(now), t("2026-11-02T09:00:00"))
        self.assertEqual(s.describe(), "Mon 09:00")


class JobFileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "vigil").mkdir()
        (self.tmp / "bin").mkdir()

    def write(self, body: str) -> Path:
        p = self.tmp / "vigil" / "jobs.toml"
        p.write_text(textwrap.dedent(body))
        return p

    def test_load_script_job(self):
        p = self.write("""
            project = "Demo App"
            [job.feed]
            kind = "script"
            run = "bin/feed.py --once"
            every = "5m"
            host = "any"
            owner = "role:po"
            why = "board stays current"
            timeout = "2m"
        """)
        proj = load(p)
        self.assertEqual(proj.name, "demo-app")
        j = proj.jobs[0]
        self.assertEqual(j.label, "vigil.demo-app.feed")
        self.assertEqual(j.run, [str(self.tmp.resolve() / "bin/feed.py"), "--once"])
        self.assertEqual(j.to_spec()["grace_s"], 180)

    def test_errors_are_collected(self):
        p = self.write("""
            [job.a]
            kind = "script"
            run = "x"
            host = "any"
            [job.b]
            kind = "nope"
        """)
        with self.assertRaises(JobFileError) as cm:
            load(p)
        msg = str(cm.exception)
        self.assertIn("job a", msg)
        self.assertIn("job b", msg)

    def test_unknown_field(self):
        p = self.write("""
            [job.a]
            kind = "script"
            run = "x"
            every = "1m"
            host = "any"
            owner = "me"
            why = "w"
            evrey = "2m"
        """)
        with self.assertRaisesRegex(JobFileError, "evrey"):
            load(p)


def _fake_launchctl(dirpath: Path) -> Path:
    """A launchctl stand-in: records calls, keeps a set of loaded labels in a file."""
    script = dirpath / "launchctl"
    script.write_text(textwrap.dedent(f"""\
        #!{sys.executable}
        import sys, json, pathlib, plistlib
        db = pathlib.Path({str(dirpath / 'loaded.json')!r})
        loaded = json.loads(db.read_text()) if db.exists() else []
        with open({str(dirpath / 'calls.log')!r}, 'a') as f:
            f.write(' '.join(sys.argv[1:]) + '\\n')
        cmd = sys.argv[1]
        if cmd == 'list':
            print('PID\\tStatus\\tLabel')
            for l in loaded:
                print(f'-\\t0\\t{{l}}')
        elif cmd == 'bootstrap':
            label = plistlib.loads(pathlib.Path(sys.argv[3]).read_bytes())['Label']
            loaded.append(label)
        elif cmd == 'bootout':
            label = sys.argv[2].split('/', 2)[2]
            if label not in loaded:
                sys.exit(3)
            loaded.remove(label)
        db.write_text(json.dumps(sorted(set(loaded))))
    """))
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script


@unittest.skipUnless(sys.platform == "darwin", "launchd rendering is macOS-only so far")
class ApplyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.env = {
            "VIGIL_STATE_DIR": str(self.tmp / "state"),
            "VIGIL_LAUNCH_AGENTS_DIR": str(self.tmp / "agents"),
            "VIGIL_LAUNCHCTL": str(_fake_launchctl(self.tmp)),
        }
        self._old = {k: os.environ.get(k) for k in self.env}
        os.environ.update(self.env)
        self.proj = self.tmp / "proj"
        (self.proj / "vigil").mkdir(parents=True)

    def tearDown(self):
        for k, v in self._old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def jobs(self, body: str):
        (self.proj / "vigil" / "jobs.toml").write_text(textwrap.dedent(body))
        return load(self.proj / "vigil" / "jobs.toml")

    JOB = """
        project = "demo"
        [job.tick]
        kind = "script"
        run = ["/bin/echo", "tick"]
        every = "{every}"
        host = "any"
        owner = "role:dev"
        why = "test"
    """

    def test_add_unchanged_update_remove(self):
        p = self.jobs(self.JOB.format(every="1m"))
        plan = applymod.plan(p)
        self.assertEqual([c.action for c in plan.changes], ["add"])
        applymod.execute(plan)
        plist = plistlib.loads(launchd.plist_path("vigil.demo.tick").read_bytes())
        self.assertEqual(plist["StartInterval"], 60)
        self.assertEqual(plist["ProgramArguments"][-3:], ["_run", "demo", "tick"])
        self.assertIn("vigil.demo.tick", launchd.loaded_labels())

        self.assertEqual([c.action for c in applymod.plan(p).changes], ["unchanged"])

        p = self.jobs(self.JOB.format(every="2m"))
        plan = applymod.plan(p)
        self.assertEqual([c.action for c in plan.changes], ["update"])
        self.assertIn("<integer>120</integer>", plan.changes[0].plist_diff)
        applymod.execute(plan)

        p = self.jobs('project = "demo"\n')
        plan = applymod.plan(p)
        self.assertEqual([c.action for c in plan.changes], ["remove"])
        applymod.execute(plan)
        self.assertFalse(launchd.plist_path("vigil.demo.tick").exists())
        self.assertNotIn("vigil.demo.tick", launchd.loaded_labels())
        self.assertEqual(state.installed_specs("demo"), [])

    def test_settings_only_change_rewrites_spec(self):
        applymod.execute(applymod.plan(self.jobs(self.JOB.format(every="1m"))))
        p = self.jobs(self.JOB.format(every="1m").replace('why = "test"', 'why = "better reason"'))
        plan = applymod.plan(p)
        self.assertEqual([c.action for c in plan.changes], ["settings"])
        applymod.execute(plan)
        self.assertEqual(state.read_spec("demo", "tick")["why"], "better reason")

    def test_hand_edit_is_a_conflict(self):
        applymod.execute(applymod.plan(self.jobs(self.JOB.format(every="1m"))))
        path = launchd.plist_path("vigil.demo.tick")
        path.write_bytes(path.read_bytes().replace(b"<integer>60</integer>", b"<integer>30</integer>"))
        p = self.jobs(self.JOB.format(every="2m"))
        plan = applymod.plan(p)
        self.assertEqual([c.action for c in plan.changes], ["conflict"])
        self.assertIn("edited by hand", plan.changes[0].detail)
        self.assertEqual([c.action for c in applymod.plan(p, force=True).changes], ["update"])

    def test_foreign_plist_is_a_conflict(self):
        launchd.agents_dir().mkdir(parents=True)
        launchd.plist_path("vigil.demo.tick").write_bytes(b"something else")
        plan = applymod.plan(self.jobs(self.JOB.format(every="1m")))
        self.assertEqual([c.action for c in plan.changes], ["conflict"])
        self.assertIn("not installed by vigil", plan.changes[0].detail)

    def test_agent_and_other_host_are_skipped(self):
        p = self.jobs("""
            [job.daily]
            kind = "agent"
            at = "07:30"
            host = "any"
            owner = "role:maintainer"
            why = "daily round"
            [job.elsewhere]
            kind = "script"
            run = "/usr/bin/true"
            every = "1m"
            host = "some-other-box"
            owner = "me"
            why = "w"
        """)
        self.assertEqual(sorted(c.action for c in applymod.plan(p).changes), ["skip", "skip"])


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self._old = os.environ.get("VIGIL_STATE_DIR")
        os.environ["VIGIL_STATE_DIR"] = str(self.tmp / "state")

    def tearDown(self):
        if self._old is None:
            os.environ.pop("VIGIL_STATE_DIR", None)
        else:
            os.environ["VIGIL_STATE_DIR"] = self._old

    def spec(self, run, timeout=None, overlap=False, every=60):
        return {
            "project": "demo", "job": "j", "label": "vigil.demo.j", "kind": "script",
            "schedule": {"every_s": every}, "host": ["any"], "owner": "me", "why": "w",
            "root": str(self.tmp), "run": run, "shell": False, "cwd": str(self.tmp),
            "timeout_s": timeout, "grace_s": 60, "env": {"GREETING": "hello"}, "overlap": overlap,
            "run_at_load": False, "restart_delay_s": 10, "agent": {},
            "applied_at": state.iso(state.now()),
        }

    def test_ok_run_writes_log_and_heartbeat(self):
        code = runner.run_job(self.spec(["/bin/sh", "-c", 'echo "$GREETING $VIGIL_JOB"']), "manual")
        self.assertEqual(code, 0)
        hb = state.read_heartbeat("demo", "j")
        self.assertEqual(hb["last_result"], "ok")
        self.assertEqual(hb["runs"], 1)
        self.assertIsNone(hb["pid"])
        self.assertIn("hello j", Path(hb["last_log"]).read_text())

    def test_failure_counts(self):
        s = self.spec(["/bin/sh", "-c", "exit 3"])
        runner.run_job(s, "manual")
        self.assertEqual(runner.run_job(s, "manual"), 3)
        hb = state.read_heartbeat("demo", "j")
        self.assertEqual((hb["last_result"], hb["consecutive_failures"]), ("failed", 2))
        runner.run_job(self.spec(["/usr/bin/true"]), "manual")
        self.assertEqual(state.read_heartbeat("demo", "j")["consecutive_failures"], 0)

    def test_missing_program(self):
        self.assertEqual(runner.run_job(self.spec(["/nonexistent/x"]), "manual"), 127)
        self.assertEqual(state.read_heartbeat("demo", "j")["last_result"], "failed")

    def test_timeout_kills_the_process_group(self):
        marker = self.tmp / "grandchild.pid"
        # the child starts a grandchild; both must be gone after the timeout
        s = self.spec(["/bin/sh", "-c", f"sleep 60 & echo $! > {marker}; wait"], timeout=1)
        start = time.monotonic()
        self.assertEqual(runner.run_job(s, "manual"), runner.EXIT_TIMEOUT)
        self.assertLess(time.monotonic() - start, 8)
        self.assertEqual(state.read_heartbeat("demo", "j")["last_result"], "timeout")
        gpid = int(marker.read_text())
        time.sleep(0.2)
        self.assertFalse(runner._alive(gpid))

    def test_no_overlap_skips_second_run(self):
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"))
        state.write_spec(self.spec(["/bin/sleep", "3"]))
        first = subprocess.Popen([sys.executable, "-m", "vigil", "_run", "demo", "j"], env=env)
        for _ in range(50):
            if state.read_heartbeat("demo", "j").get("state") == "running":
                break
            time.sleep(0.1)
        self.assertEqual(runner.run_job(state.read_spec("demo", "j"), "manual"), 0)
        hb = state.read_heartbeat("demo", "j")
        self.assertEqual(hb["skips"], 1)
        self.assertEqual(first.wait(timeout=10), 0)
        self.assertEqual(state.read_heartbeat("demo", "j")["runs"], 1)

    def test_stop(self):
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"))
        state.write_spec(self.spec(["/bin/sleep", "30"]))
        proc = subprocess.Popen([sys.executable, "-m", "vigil", "_run", "demo", "j"], env=env)
        for _ in range(50):
            if state.read_heartbeat("demo", "j").get("state") == "running":
                break
            time.sleep(0.1)
        child = state.read_heartbeat("demo", "j")["pid"]
        # stop_job polls for the wrapper to vanish; reap it in parallel so it does not linger as a zombie
        import threading
        threading.Thread(target=proc.wait, daemon=True).start()
        self.assertEqual(runner.stop_job(state.read_spec("demo", "j")), "stopped")
        self.assertEqual(state.read_heartbeat("demo", "j")["last_result"], "stopped")
        time.sleep(0.2)
        self.assertFalse(runner._alive(child))

    def test_status_states(self):
        s = self.spec(["/bin/sh", "-c", "exit 1"])
        s["applied_at"] = state.iso(state.now() - dt.timedelta(hours=1))
        state.write_spec(s)
        loaded = {"vigil.demo.j": None}
        st = statusmod.job_status(s, loaded, state.now())
        self.assertEqual(st["state"], "late")  # never ran, applied an hour ago, every 60s
        runner.run_job(s, "manual")
        self.assertEqual(statusmod.job_status(s, loaded, state.now())["state"], "failing")
        s["run"] = ["/usr/bin/true"]
        runner.run_job(s, "manual")
        self.assertEqual(statusmod.job_status(s, loaded, state.now())["state"], "ok")
        self.assertEqual(statusmod.job_status(s, {}, state.now())["state"], "unloaded")
        json.dumps(statusmod.job_status(s, loaded, state.now()))


if __name__ == "__main__":
    unittest.main()
