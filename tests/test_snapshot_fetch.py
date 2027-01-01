"""LOCAL-MEDIA-S-SNAPSHOT-FETCH's fetch, against a server on this host."""

from __future__ import annotations

import base64
import io
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from PIL import Image

from onvif_tt.cases import media
from onvif_tt.runtime.dut import DUTConfig


def _jpeg() -> bytes:
    out = io.BytesIO()
    Image.effect_noise((160, 120), 60).save(out, "JPEG")
    return out.getvalue()


JPEG = _jpeg()
BASIC = "Basic " + base64.b64encode(b"cam:secret").decode()


@pytest.fixture
def device():
    """``serve(path, status, headers, body, needs_login)``; ``seen`` holds the
    (path, Authorization) of every request."""
    routes, seen = {}, []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            login = self.headers.get("Authorization")
            seen.append((self.path, login))
            status, headers, body, needs_login = routes[self.path]
            if needs_login and login != BASIC:
                status, body = 401, b""
            else:
                headers = {k: v for k, v in headers.items() if k != "WWW-Authenticate"}
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    class Device:
        base = f"http://127.0.0.1:{server.server_port}"
        config = DUTConfig(host="127.0.0.1", user="cam", password="secret", timeout=2)

        def serve(self, path, status=200, headers=None, body=JPEG, needs_login=False):
            routes[path] = (status, headers or {}, body, needs_login)

        def fault(self, path):
            return media._snapshot_fault(self.base + path, self.config)

    dev = Device()
    dev.seen = seen
    yield dev
    server.shutdown()
    server.server_close()


def test_open_and_basic_snapshots_pass(device):
    device.serve("/open")
    device.serve("/basic", headers={"WWW-Authenticate": 'Basic realm="No Digest here"'},
                 needs_login=True)
    assert device.fault("/open") is None
    assert device.fault("/basic") is None
    assert device.seen == [("/open", None), ("/basic", None), ("/basic", BASIC)]


def test_refused_login_is_a_fault(device):
    device.config.password = "other"
    device.serve("/a", headers={"WWW-Authenticate": 'Basic realm="x"'}, needs_login=True)
    assert "answered 401 (Basic" in device.fault("/a")


@pytest.mark.parametrize("body", [JPEG[: len(JPEG) // 2], b"\xff\xd8\xff", b"<html>"])
def test_a_picture_that_does_not_decode_is_a_fault(device, body):
    device.serve("/a", body=body)
    assert "not a JPEG that decodes" in device.fault("/a")


def test_password_stays_with_the_device(device):
    other = device.base.replace("127.0.0.1", "127.0.0.2")
    assert "not on 127.0.0.1" in media._snapshot_fault(other + "/a", device.config)
    device.serve("/away", 302, {"Location": other + "/a"}, b"")
    assert "not on 127.0.0.1" in device.fault("/away")
    assert device.seen == [("/away", None)]


def test_only_the_configured_name_or_its_address_is_asked(device):
    named = device.base.replace("127.0.0.1", "localhost") + "/a"
    device.serve("/a")
    # it resolves to the device now, and need not when the password is sent
    assert "not on 127.0.0.1" in media._snapshot_fault(named, device.config)
    assert device.seen == []
    device.config.host = "localhost"
    assert device.fault("/a") is None


def test_redirect_within_the_device_is_followed(device):
    device.serve("/old", 302, {"Location": "/new"}, b"")
    device.serve("/new")
    device.serve("/loop", 302, {"Location": "/loop"}, b"")
    assert device.fault("/old") is None
    assert device.fault("/loop") == "too many redirects"


def test_a_login_in_the_address_is_refused_and_not_reported(device):
    uri = device.base.replace("http://", "http://admin:hunter2@") + "/a"
    fault = media._snapshot_fault(uri, device.config)
    assert "login of its own" in fault and "hunter2" not in fault
    assert device.seen == []


def test_body_is_bounded(device, monkeypatch):
    monkeypatch.setattr(media, "_SNAPSHOT_MAX_BYTES", 1000)
    device.serve("/a")
    assert device.fault("/a") == "the body does not end"


def test_a_dead_address_is_a_fault_of_its_own(device):
    assert media._snapshot_fault("http://127.0.0.1:1/a", device.config).startswith("no reply")


@pytest.mark.parametrize("challenge, schemes", [
    ('Basic realm="Digest, login"', {"basic"}),
    ('Digest realm="a", nonce="b", qop="auth", Basic realm="c"', {"digest", "basic"}),
    ('Basic realm="a \\" Digest x"', {"basic"}),
    ("Negotiate, Basic realm=x", {"negotiate", "basic"}),
    ("", set()),
])
def test_offered_schemes(challenge, schemes):
    assert media._offered_schemes(challenge) == schemes
