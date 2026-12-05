"""`watch`: poll a `serve` instance and run actions when conditions change.

Each rule names a condition. When the condition becomes true (and, with
`for`, stays true that many seconds) the rule fires its actions once. It
fires again only after the condition has been false in between.
"""
import json
import logging
import shlex
import subprocess
import threading
import time
import tomllib
import urllib.error
import urllib.request

log = logging.getLogger("apcupsd-json.watch")

CONDITIONS = ("on_battery", "online", "low_battery", "comm_lost", "unreachable", "reachable")
# Conditions about the link to the server itself; every other condition needs a status.
LINK_CONDITIONS = ("unreachable", "reachable")

TOP_KEYS = {"server", "interval", "timeout", "shutdown_command", "action_timeout", "rule"}
RULE_KEYS = {"name", "when", "battery_below", "runtime_below", "for", "on_start",
             "message", "run", "webhook", "webhook_format", "webhook_headers", "shutdown"}


class ConfigError(ValueError):
    pass


class Rule:
    def __init__(self, raw, index):
        unknown = set(raw) - RULE_KEYS
        if unknown:
            raise ConfigError("rule %d: unknown key(s): %s" % (index, ", ".join(sorted(unknown))))
        self.name = raw.get("name", "rule %d" % index)
        self.when = raw.get("when")
        if self.when not in CONDITIONS:
            raise ConfigError("%s: 'when' must be one of %s" % (self.name, ", ".join(CONDITIONS)))
        self.battery_below = raw.get("battery_below")
        self.runtime_below = raw.get("runtime_below")
        if self.when in LINK_CONDITIONS and (self.battery_below is not None
                                             or self.runtime_below is not None):
            raise ConfigError("%s: thresholds cannot be used with when = '%s'"
                              % (self.name, self.when))
        self.hold = float(raw.get("for", 0))
        self.on_start = bool(raw.get("on_start", False))
        self.message = raw.get("message", "%s: %s" % (self.name, self.when))
        run = raw.get("run")
        self.run = shlex.split(run) if isinstance(run, str) else run
        self.webhook = raw.get("webhook")
        self.webhook_format = raw.get("webhook_format", "json")
        if self.webhook_format not in ("json", "text"):
            raise ConfigError("%s: webhook_format must be 'json' or 'text'" % self.name)
        self.webhook_headers = raw.get("webhook_headers", {})
        self.shutdown = bool(raw.get("shutdown", False))
        if not (self.run or self.webhook or self.shutdown):
            raise ConfigError("%s: needs at least one action (run, webhook or shutdown)"
                              % self.name)
        # runtime state
        self.armed = True
        self.since = None

    def matches(self, status):
        if self.when == "unreachable":
            return status is None
        if self.when == "reachable":
            return status is not None
        if status.get(self.when) is not True:
            return False
        if self.battery_below is not None:
            pct = status.get("battery_percent")
            if pct is None or pct >= self.battery_below:
                return False
        if self.runtime_below is not None:
            mins = status.get("runtime_minutes")
            if mins is None or mins >= self.runtime_below:
                return False
        return True

    def describe(self):
        parts = ["when %s" % self.when]
        if self.battery_below is not None:
            parts.append("battery < %s%%" % self.battery_below)
        if self.runtime_below is not None:
            parts.append("runtime < %s min" % self.runtime_below)
        if self.hold:
            parts.append("for %gs" % self.hold)
        actions = []
        if self.run:
            actions.append("run %s" % shlex.join(self.run))
        if self.webhook:
            actions.append("POST %s (%s)" % (self.webhook, self.webhook_format))
        if self.shutdown:
            actions.append("shut down")
        return "%s: %s -> %s" % (self.name, ", ".join(parts), "; ".join(actions))


class Config:
    def __init__(self, raw):
        unknown = set(raw) - TOP_KEYS
        if unknown:
            raise ConfigError("unknown top-level key(s): %s" % ", ".join(sorted(unknown)))
        if "server" not in raw:
            raise ConfigError("'server' is required, e.g. server = \"http://ups-host:8080\"")
        self.server = raw["server"].rstrip("/")
        self.interval = float(raw.get("interval", 10))
        self.timeout = float(raw.get("timeout", 5))
        self.action_timeout = float(raw.get("action_timeout", 60))
        cmd = raw.get("shutdown_command", ["systemctl", "poweroff"])
        self.shutdown_command = shlex.split(cmd) if isinstance(cmd, str) else cmd
        rules = raw.get("rule", [])
        if not rules:
            raise ConfigError("no [[rule]] entries")
        self.rules = [Rule(r, i + 1) for i, r in enumerate(rules)]

    @classmethod
    def load(cls, path):
        with open(path, "rb") as fh:
            try:
                return cls(tomllib.load(fh))
            except tomllib.TOMLDecodeError as e:
                raise ConfigError("%s: %s" % (path, e)) from None


class _Fields(dict):
    """format_map helper: unknown {names} are left as they are."""
    def __missing__(self, key):
        return "{%s}" % key


def _fmt(template, fields):
    try:
        return template.format_map(fields)
    except (ValueError, IndexError, AttributeError):
        return template


class Watcher:
    def __init__(self, config, dry_run=False, fetch=None, clock=time.monotonic):
        self.config = config
        self.dry_run = dry_run
        self.fetch = fetch or self._fetch
        self.clock = clock
        self.first = True
        self.last_status = None
        self.threads = []

    def _fetch(self):
        """Return the /status object, or None if the server or apcupsd is unavailable."""
        url = self.config.server + "/status"
        try:
            with urllib.request.urlopen(url, timeout=self.config.timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            e.close()
            log.warning("%s returned HTTP %d", url, e.code)
        except (OSError, ValueError) as e:
            log.warning("cannot read %s: %s", url, e)
        return None

    def tick(self):
        """Poll once and fire any rules whose condition was met. Returns the rules fired."""
        status = self.fetch()
        if status is not None:
            self.last_status = status
        now = self.clock()
        fired = []
        for rule in self.config.rules:
            if status is None and rule.when not in LINK_CONDITIONS:
                continue  # no data: keep this rule's state as it was
            if not rule.matches(status):
                rule.since = None
                rule.armed = True
                continue
            if rule.since is None:
                rule.since = now
                if self.first and not rule.on_start:
                    rule.armed = False
                    log.info("%s: already true at start, waiting for it to clear", rule.name)
            if rule.armed and now - rule.since >= rule.hold:
                rule.armed = False
                fired.append(rule)
                self.fire(rule, status)
        self.first = False
        return fired

    def fire(self, rule, status):
        fields = _Fields()
        source = status if status is not None else (self.last_status or {})
        for k, v in source.items():
            if not isinstance(v, (dict, list)):
                fields[k] = "" if v is None else v
        fields["rule"] = rule.name
        fields["when"] = rule.when
        message = _fmt(rule.message, fields)
        fields["message"] = message
        log.warning("FIRED %s: %s", rule.name, message)

        if rule.run:
            argv = [_fmt(a, fields) for a in rule.run]
            env = {"UPS_RULE": rule.name, "UPS_WHEN": rule.when, "UPS_MESSAGE": message,
                   "UPS_STATUS_JSON": json.dumps(status)}
            for k, v in fields.items():
                env.setdefault("UPS_" + str(k).upper(), str(v))
            self._spawn("run " + shlex.join(argv), self._run_command, argv, env)
        if rule.webhook:
            if rule.webhook_format == "text":
                body, ctype = message.encode(), "text/plain; charset=utf-8"
            else:
                body = json.dumps({"rule": rule.name, "when": rule.when,
                                   "message": message, "status": status}).encode()
                ctype = "application/json"
            headers = {"Content-Type": ctype}
            headers.update({k: _fmt(str(v), fields) for k, v in rule.webhook_headers.items()})
            self._spawn("POST " + rule.webhook, self._post, rule.webhook, body, headers)
        if rule.shutdown:
            argv = self.config.shutdown_command
            self._spawn("shutdown: " + shlex.join(argv), self._run_command, argv, {})

    def _spawn(self, label, fn, *args):
        if self.dry_run:
            log.warning("dry run, not doing: %s", label)
            return
        log.info("doing: %s", label)
        t = threading.Thread(target=self._guard, args=(label, fn) + args, daemon=True)
        t.start()
        self.threads.append(t)
        self.threads = [t for t in self.threads if t.is_alive()]

    def _guard(self, label, fn, *args):
        try:
            fn(*args)
        except Exception as e:  # report and keep watching
            log.error("%s failed: %s", label, e)

    def _run_command(self, argv, extra_env):
        import os
        env = dict(os.environ)
        env.update(extra_env)
        proc = subprocess.run(argv, env=env, timeout=self.config.action_timeout,
                              capture_output=True, text=True)
        out = (proc.stdout + proc.stderr).strip()
        level = logging.INFO if proc.returncode == 0 else logging.ERROR
        log.log(level, "%s exited %d%s", shlex.join(argv), proc.returncode,
                (": " + out[:500]) if out else "")

    def _post(self, url, body, headers):
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=self.config.action_timeout) as r:
            log.info("POST %s -> HTTP %d", url, r.status)

    def wait_for_actions(self, timeout=None):
        for t in self.threads:
            t.join(timeout)


def run(args):
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(levelname)s %(message)s")
    try:
        config = Config.load(args.config)
    except (OSError, ConfigError) as e:
        log.error("%s", e)
        return 2
    if args.check:
        print("server: %s (every %gs)" % (config.server, config.interval))
        for rule in config.rules:
            print("  " + rule.describe())
        return 0
    watcher = Watcher(config, dry_run=args.dry_run)
    log.info("watching %s every %gs, %d rule(s)%s", config.server, config.interval,
             len(config.rules), " (dry run)" if args.dry_run else "")
    try:
        while True:
            watcher.tick()
            if args.once:
                watcher.wait_for_actions(config.action_timeout)
                return 0
            time.sleep(config.interval)
    except KeyboardInterrupt:
        return 0
