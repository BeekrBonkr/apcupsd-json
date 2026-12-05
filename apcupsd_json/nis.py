"""apcupsd Network Information Server (NIS) client and status summary."""
import socket
import struct


def _recv_exact(sock, n):
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("apcupsd closed the connection early")
        buf += chunk
    return buf


def nis_status(host="127.0.0.1", port=3551, timeout=5.0):
    """Fetch every status field from apcupsd's NIS.

    The protocol is a stream of frames, each a 2-byte big-endian length
    followed by that many bytes. A zero-length frame ends the reply.
    """
    fields = {}
    with socket.create_connection((host, port), timeout=timeout) as s:
        s.sendall(struct.pack(">H", 6) + b"status")
        while True:
            (n,) = struct.unpack(">H", _recv_exact(s, 2))
            if n == 0:
                break
            line = _recv_exact(s, n).decode("utf-8", errors="replace")
            key, _, value = line.partition(":")
            fields[key.strip()] = value.strip()
    return fields


def _num(fields, key):
    """First numeric token of a field like '13.9 Minutes', or None."""
    raw = fields.get(key)
    if not raw:
        return None
    try:
        return float(raw.split()[0])
    except (ValueError, IndexError):
        return None


def _int(fields, key):
    value = _num(fields, key)
    return int(value) if value is not None else None


def summarize(f, include_serial=True):
    """Turn raw apcupsd fields into the /status JSON object."""
    flags = f.get("STATUS", "").split()
    load_pct = _num(f, "LOADPCT")
    nom_power = _num(f, "NOMPOWER")
    summary = {
        "timestamp": f.get("DATE"),
        "name": f.get("UPSNAME"),
        "model": f.get("MODEL"),
        "serial": f.get("SERIALNO"),
        "status": flags,
        "online": "ONLINE" in flags,
        "on_battery": "ONBATT" in flags,
        "low_battery": "LOWBATT" in flags,
        "comm_lost": "COMMLOST" in flags,
        "battery_percent": _num(f, "BCHARGE"),
        "runtime_minutes": _num(f, "TIMELEFT"),
        "load_percent": load_pct,
        "load_watts": (round(load_pct / 100 * nom_power, 1)
                       if load_pct is not None and nom_power else None),
        "nominal_power_watts": nom_power,
        "line_voltage": _num(f, "LINEV"),
        "battery_voltage": _num(f, "BATTV"),
        "time_on_battery_seconds": _int(f, "TONBATT"),
        "cumulative_on_battery_seconds": _int(f, "CUMONBATT"),
        "transfer_count": _int(f, "NUMXFERS"),
        "last_transfer_reason": f.get("LASTXFER"),
        "last_transfer_off_battery": f.get("XOFFBATT"),
        "battery_date": f.get("BATTDATE"),
        "self_test": f.get("SELFTEST"),
        "shutdown_thresholds": {
            "battery_percent": _num(f, "MBATTCHG"),
            "runtime_minutes": _num(f, "MINTIMEL"),
            "max_seconds_on_battery": _int(f, "MAXTIME"),
        },
    }
    if not include_serial:
        del summary["serial"]
    return summary
