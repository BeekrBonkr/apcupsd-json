"""Command line: `apcupsd-json serve` and `apcupsd-json watch`."""
import argparse
import os
import sys

from . import __version__


def _env_bool(name):
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def build_parser():
    env = os.environ.get
    p = argparse.ArgumentParser(
        prog="apcupsd-json",
        description="JSON API for an apcupsd UPS (serve), and a client that acts on it (watch).",
    )
    p.add_argument("--version", action="version", version="%(prog)s " + __version__)
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("serve", help="serve UPS status from apcupsd as JSON over HTTP",
                       epilog="Every option can also be set with the environment variable shown.")
    s.add_argument("--host", default=env("UPS_API_HOST", "127.0.0.1"),
                   help="address to listen on (UPS_API_HOST, default 127.0.0.1)")
    s.add_argument("--port", type=int, default=int(env("UPS_API_PORT", "8080")),
                   help="port to listen on (UPS_API_PORT, default 8080)")
    s.add_argument("--nis-host", default=env("APCUPSD_NIS_HOST", "127.0.0.1"),
                   help="apcupsd NIS address (APCUPSD_NIS_HOST, default 127.0.0.1)")
    s.add_argument("--nis-port", type=int, default=int(env("APCUPSD_NIS_PORT", "3551")),
                   help="apcupsd NIS port (APCUPSD_NIS_PORT, default 3551)")
    s.add_argument("--timeout", type=float, default=float(env("APCUPSD_NIS_TIMEOUT", "5")),
                   help="seconds to wait for apcupsd (APCUPSD_NIS_TIMEOUT, default 5)")
    s.add_argument("--cors-origin", default=env("UPS_API_CORS_ORIGIN", ""),
                   help="value for Access-Control-Allow-Origin, e.g. '*' "
                        "(UPS_API_CORS_ORIGIN, default: header not sent)")
    s.add_argument("--hide-serial", action="store_true",
                   default=_env_bool("UPS_API_HIDE_SERIAL"),
                   help="leave the UPS serial number out of responses (UPS_API_HIDE_SERIAL=1)")
    s.add_argument("--quiet", action="store_true", default=_env_bool("UPS_API_QUIET"),
                   help="do not log requests (UPS_API_QUIET=1)")

    w = sub.add_parser("watch", help="poll a serve instance and run actions on UPS events")
    w.add_argument("-c", "--config", default=env("UPS_WATCH_CONFIG", "watch.toml"),
                   help="rules file (UPS_WATCH_CONFIG, default ./watch.toml)")
    w.add_argument("--check", action="store_true",
                   help="validate the config, print the rules and exit")
    w.add_argument("--dry-run", action="store_true",
                   help="log what would be done instead of doing it")
    w.add_argument("--once", action="store_true", help="poll once, then exit")
    w.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.command == "serve":
        from .server import run
        return run(args)
    from .watch import run
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
