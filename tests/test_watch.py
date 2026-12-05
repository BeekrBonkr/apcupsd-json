"""Tests for the watch client's rule engine, with a fake clock and fake statuses."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from apcupsd_json import watch  # noqa: E402
from apcupsd_json.watch import Config, ConfigError, Watcher  # noqa: E402

ONLINE = {"online": True, "on_battery": False, "low_battery": False, "comm_lost": False,
          "battery_percent": 100.0, "runtime_minutes": 12.8}


def onbatt(pct, mins):
    return dict(ONLINE, online=False, on_battery=True, battery_percent=pct, runtime_minutes=mins)


class Harness:
    """Feeds a scripted sequence of statuses; records fired rules instead of acting."""

    def __init__(self, rules, **top):
        self.config = Config(dict({"server": "http://ups:8080", "rule": rules}, **top))
        self.now = 0.0
        self.status = ONLINE
        self.watcher = Watcher(self.config, fetch=lambda: self.status, clock=lambda: self.now)
        self.fired = []
        self.watcher.fire = lambda rule, status: self.fired.append(rule.name)

    def step(self, status, advance=10):
        self.status = status
        self.watcher.tick()
        self.now += advance
        names, self.fired = self.fired, []
        return names


class RuleTest(unittest.TestCase):
    def test_fires_once_per_transition(self):
        h = Harness([{"name": "batt", "when": "on_battery", "run": "true"}])
        self.assertEqual(h.step(ONLINE), [])
        self.assertEqual(h.step(onbatt(90, 10)), ["batt"])
        self.assertEqual(h.step(onbatt(80, 9)), [])
        self.assertEqual(h.step(ONLINE), [])
        self.assertEqual(h.step(onbatt(70, 8)), ["batt"])

    def test_power_restored_does_not_fire_at_start(self):
        h = Harness([{"name": "back", "when": "online", "run": "true"}])
        self.assertEqual(h.step(ONLINE), [])
        self.assertEqual(h.step(onbatt(90, 10)), [])
        self.assertEqual(h.step(ONLINE), ["back"])

    def test_on_start(self):
        h = Harness([{"name": "low", "when": "on_battery", "runtime_below": 5,
                      "on_start": True, "shutdown": True}])
        self.assertEqual(h.step(onbatt(20, 3)), ["low"])

    def test_already_true_at_start_waits_without_on_start(self):
        h = Harness([{"name": "batt", "when": "on_battery", "run": "true"}])
        self.assertEqual(h.step(onbatt(90, 10)), [])
        self.assertEqual(h.step(ONLINE), [])
        self.assertEqual(h.step(onbatt(90, 10)), ["batt"])

    def test_thresholds(self):
        h = Harness([{"name": "b", "when": "on_battery", "battery_below": 50, "run": "true"},
                     {"name": "r", "when": "on_battery", "runtime_below": 5, "run": "true"}])
        h.step(ONLINE)
        self.assertEqual(h.step(onbatt(60, 8)), [])
        self.assertEqual(h.step(onbatt(45, 6)), ["b"])
        self.assertEqual(h.step(onbatt(40, 4)), ["r"])

    def test_hold_time(self):
        h = Harness([{"name": "held", "when": "on_battery", "for": 30, "run": "true"}])
        h.step(ONLINE)
        self.assertEqual(h.step(onbatt(90, 10)), [])      # t=10, held 0s
        self.assertEqual(h.step(onbatt(90, 10)), [])      # t=20, held 10s
        self.assertEqual(h.step(ONLINE), [])              # blip clears the timer
        self.assertEqual(h.step(onbatt(90, 10)), [])      # t=40, held 0s
        for _ in range(2):
            self.assertEqual(h.step(onbatt(90, 10)), [])  # held 10s, 20s
        self.assertEqual(h.step(onbatt(90, 10)), ["held"])  # held 30s

    def test_unreachable_freezes_other_rules(self):
        h = Harness([{"name": "batt", "when": "on_battery", "for": 20, "run": "true"},
                     {"name": "lost", "when": "unreachable", "for": 20, "run": "true"},
                     {"name": "found", "when": "reachable", "run": "true"}])
        h.step(ONLINE)
        self.assertEqual(h.step(onbatt(90, 10)), [])
        self.assertEqual(h.step(None), [])
        self.assertEqual(h.step(None), [])
        self.assertEqual(h.step(None), ["lost"])
        # back with data: batt's timer kept running from before the outage
        self.assertEqual(h.step(onbatt(80, 9)), ["batt", "found"])


class ConfigTest(unittest.TestCase):
    def bad(self, raw):
        with self.assertRaises(ConfigError):
            Config(raw)

    def test_validation(self):
        rule = {"when": "on_battery", "run": "true"}
        self.bad({"rule": [rule]})                                      # no server
        self.bad({"server": "http://x", "rule": []})                    # no rules
        self.bad({"server": "http://x", "rule": [rule], "intervall": 5})  # typo at top
        self.bad({"server": "http://x", "rule": [dict(rule, when="power_out")]})
        self.bad({"server": "http://x", "rule": [dict(rule, runtime_bellow=5)]})
        self.bad({"server": "http://x", "rule": [{"when": "on_battery"}]})  # no action
        self.bad({"server": "http://x", "rule": [dict(rule, when="unreachable",
                                                      battery_below=5)]})

    def test_load_example(self):
        path = os.path.join(os.path.dirname(__file__), "..", "examples", "watch.toml")
        config = Config.load(path)
        self.assertTrue(config.rules)


class ActionTest(unittest.TestCase):
    def test_run_command_gets_message_and_env(self):
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "out")
            config = Config({"server": "http://ups:8080", "rule": [{
                "name": "batt", "when": "on_battery",
                "message": "on battery at {battery_percent}%",
                "run": ["sh", "-c", 'printf "%s|%s|%s" "$1" "$UPS_RUNTIME_MINUTES" "$UPS_RULE" > "$2"',
                        "sh", "{message}", out],
            }]})
            status = onbatt(42.0, 7.5)
            w = Watcher(config, fetch=lambda: status)
            w.first = False
            self.assertEqual([r.name for r in w.tick()], ["batt"])
            w.wait_for_actions(10)
            with open(out) as fh:
                self.assertEqual(fh.read(), "on battery at 42.0%|7.5|batt")

    def test_dry_run_does_nothing(self):
        config = Config({"server": "http://ups:8080",
                         "shutdown_command": ["false"],
                         "rule": [{"when": "on_battery", "shutdown": True}]})
        w = Watcher(config, dry_run=True, fetch=lambda: onbatt(1, 1))
        w.first = False
        with self.assertLogs(watch.log, "WARNING") as logs:
            w.tick()
        self.assertEqual(w.threads, [])
        self.assertTrue(any("dry run" in line for line in logs.output))


if __name__ == "__main__":
    unittest.main()
