"""Tests against a fake apcupsd NIS server. No UPS needed.

Run from the repo root:  python3 -m unittest discover -s tests
"""
import json
import os
import socket
import socketserver
import struct
import sys
import threading
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from apcupsd_json import cli, nis, server  # noqa: E402

SAMPLE = """\
APC      : 001,036,0868
DATE     : 2026-01-01 12:00:00 +0000
HOSTNAME : example
VERSION  : 3.14.14 (31 May 2016) debian
UPSNAME  : example-ups
CABLE    : USB Cable
DRIVER   : USB UPS Driver
UPSMODE  : Stand Alone
MODEL    : Back-UPS NS 1500M2
STATUS   : ONLINE
LINEV    : 121.0 Volts
LOADPCT  : 34.0 Percent
BCHARGE  : 100.0 Percent
TIMELEFT : 12.8 Minutes
MBATTCHG : 5 Percent
MINTIMEL : 3 Minutes
MAXTIME  : 0 Seconds
LASTXFER : Low line voltage
NUMXFERS : 2
TONBATT  : 0 Seconds
CUMONBATT: 41 Seconds
XOFFBATT : N/A
SELFTEST : NO
BATTV    : 27.4 Volts
BATTDATE : 2023-06-03
NOMPOWER : 900 Watts
SERIALNO : 0000000TEST0
END APC  : 2026-01-01 12:00:01 +0000
"""


def frame(data):
    return struct.pack(">H", len(data)) + data


class FakeNIS(socketserver.BaseRequestHandler):
    lines = SAMPLE.splitlines()

    def handle(self):
        (n,) = struct.unpack(">H", self.request.recv(2))
        cmd = self.request.recv(n)
        if cmd != b"status":
            return
        for line in self.lines:
            self.request.sendall(frame((line + "\n").encode()))
        self.request.sendall(struct.pack(">H", 0))


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class APITest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        socketserver.TCPServer.allow_reuse_address = True
        cls.nis = socketserver.ThreadingTCPServer(("127.0.0.1", 0), FakeNIS)
        threading.Thread(target=cls.nis.serve_forever, daemon=True).start()
        cls.servers = []

    @classmethod
    def tearDownClass(cls):
        cls.nis.shutdown()
        cls.nis.server_close()
        for srv in cls.servers:
            srv.shutdown()
            srv.server_close()

    def start(self, *extra, nis_port=None):
        port = free_port()
        args = ["serve", "--port", str(port), "--quiet",
                "--nis-port", str(nis_port or self.nis.server_address[1]), *extra]
        srv = server.make_server(cli.build_parser().parse_args(args))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.servers.append(srv)
        return "http://127.0.0.1:%d" % port

    def get(self, url):
        try:
            with urllib.request.urlopen(url, timeout=5) as r:
                return r.status, dict(r.headers), json.loads(r.read())
        except urllib.error.HTTPError as e:
            with e:
                return e.code, dict(e.headers), json.loads(e.read())

    def test_nis_client_parses_fields(self):
        fields = nis.nis_status("127.0.0.1", self.nis.server_address[1])
        self.assertEqual(fields["MODEL"], "Back-UPS NS 1500M2")
        self.assertEqual(fields["CUMONBATT"], "41 Seconds")
        self.assertEqual(fields["DATE"], "2026-01-01 12:00:00 +0000")

    def test_status(self):
        code, headers, body = self.get(self.start() + "/status")
        self.assertEqual(code, 200)
        self.assertTrue(body["online"])
        self.assertFalse(body["on_battery"])
        self.assertEqual(body["status"], ["ONLINE"])
        self.assertEqual(body["battery_percent"], 100.0)
        self.assertEqual(body["runtime_minutes"], 12.8)
        self.assertEqual(body["load_watts"], 306.0)
        self.assertEqual(body["transfer_count"], 2)
        self.assertEqual(body["cumulative_on_battery_seconds"], 41)
        self.assertEqual(body["shutdown_thresholds"]["runtime_minutes"], 3.0)
        self.assertEqual(body["serial"], "0000000TEST0")
        self.assertNotIn("Access-Control-Allow-Origin", headers)

    def test_raw(self):
        code, _, body = self.get(self.start() + "/raw/")
        self.assertEqual(code, 200)
        self.assertEqual(body["UPSNAME"], "example-ups")

    def test_health_and_index(self):
        base = self.start()
        self.assertEqual(self.get(base + "/health")[2], {"ok": True})
        self.assertEqual(self.get(base + "/")[2]["endpoints"], ["/status", "/raw", "/health"])
        self.assertEqual(self.get(base + "/nope")[0], 404)

    def test_hide_serial_and_cors(self):
        base = self.start("--hide-serial", "--cors-origin", "*")
        _, headers, status = self.get(base + "/status")
        self.assertNotIn("serial", status)
        self.assertEqual(headers["Access-Control-Allow-Origin"], "*")
        self.assertNotIn("SERIALNO", self.get(base + "/raw")[2])

    def test_apcupsd_down(self):
        code, _, body = self.get(self.start(nis_port=free_port()) + "/health")
        self.assertEqual(code, 503)
        self.assertIn("cannot reach apcupsd", body["error"])

    def test_on_battery_summary(self):
        f = nis.nis_status("127.0.0.1", self.nis.server_address[1])
        f["STATUS"] = "ONBATT LOWBATT"
        f["LOADPCT"] = ""
        s = nis.summarize(f)
        self.assertTrue(s["on_battery"] and s["low_battery"])
        self.assertFalse(s["online"])
        self.assertIsNone(s["load_watts"])


if __name__ == "__main__":
    unittest.main()
