"""`serve`: read-only HTTP JSON API in front of apcupsd."""
import json
import struct
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import __version__
from .nis import nis_status, summarize

ENDPOINTS = ("/status", "/raw", "/health")


class Handler(BaseHTTPRequestHandler):
    server_version = "apcupsd-json/" + __version__
    config = None  # argparse.Namespace, set by make_server()

    def _send(self, code, payload):
        body = json.dumps(payload, indent=2).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if self.config.cors_origin:
            self.send_header("Access-Control-Allow-Origin", self.config.cors_origin)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        cfg = self.config
        path = self.path.split("?", 1)[0].rstrip("/") or "/"
        if path == "/":
            return self._send(200, {"endpoints": list(ENDPOINTS)})
        if path not in ENDPOINTS:
            return self._send(404, {"error": "not found"})
        try:
            fields = nis_status(cfg.nis_host, cfg.nis_port, cfg.timeout)
        except (OSError, ConnectionError, struct.error) as e:
            return self._send(503, {"error": "cannot reach apcupsd: %s" % e})
        if path == "/health":
            return self._send(200, {"ok": True})
        if path == "/raw":
            if cfg.hide_serial:
                fields.pop("SERIALNO", None)
            return self._send(200, fields)
        return self._send(200, summarize(fields, include_serial=not cfg.hide_serial))

    def log_message(self, fmt, *args):
        if not self.config.quiet:
            sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))


def make_server(config):
    handler = type("ConfiguredHandler", (Handler,), {"config": config})
    return ThreadingHTTPServer((config.host, config.port), handler)


def run(config):
    srv = make_server(config)
    print("apcupsd-json serve: listening on %s:%d, apcupsd at %s:%d"
          % (config.host, config.port, config.nis_host, config.nis_port), flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0
