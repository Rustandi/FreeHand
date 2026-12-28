"""The model calls of one turn share one connection (auth.Line); no other call finds a connection left by an earlier."""
from __future__ import annotations

import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from fakes import call, make_session, meta, say, stream_events
from freehand.runtime import agent as runtime, auth


class Service:
    """A Responses API on HTTP/1.1, which leaves connections open. Each entry of *script*: the output of one reply, or
    a function that answers with the handler itself. `seen` has the number of the connection each request came on."""

    def __init__(self, script):
        self.script, self.seen, self.opened, self.sockets = list(script), [], 0, []
        srv = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def setup(self):
                super().setup()
                srv.opened += 1
                self.number = srv.opened
                srv.sockets.append(self.connection)

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                srv.seen.append(self.number)
                entry = srv.script[len(srv.seen) - 1]
                if callable(entry):
                    entry(self)
                else:
                    self.stream(entry)

            def stream(self, output, end=b"0\r\n\r\n"):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                resp = {"id": "r", "status": "completed", "model": "fake", "output": output,
                        "usage": {"input_tokens": 10, "output_tokens": 5}}
                for event in [*stream_events(resp)]:
                    data = f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode()
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
                self.wfile.write(end)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/v1"
        threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


REAL_RULE = auth.Line.takes


@pytest.fixture
def run(tmp_path, monkeypatch):
    """Run a turn against a scripted service. Its address is http://, as no test has a certificate."""
    monkeypatch.setattr(auth.Line, "takes", staticmethod(lambda req: True))
    monkeypatch.setattr(runtime, "RETRY_DELAY_S", 0.01)
    started = []

    def start(*script):
        srv = Service(script)
        started.append(srv)
        agent = runtime.Agent(make_session(tmp_path, srv.url, provider="openai-responses"))
        agent.log_to_stderr = False
        return srv, agent
    yield start
    for srv in started:
        srv.close()


def bash(k, command="true"):
    return [call("bash", k, command=command)]


def test_the_calls_of_a_turn_share_a_connection_that_is_closed_with_the_turn(run):
    srv, agent = run(bash(1), bash(2), [say("One.")], [say("Two.")])
    agent.start()
    assert agent.submit("first") == ("replied", "One.")
    assert srv.seen == [1, 1, 1]
    assert agent.line._idle is None and agent.line._busy is None and agent.line.context is None
    assert agent.submit("second") == ("replied", "Two.")
    assert srv.seen == [1, 1, 1, 2]


def test_a_plain_http_service_gets_a_connection_for_each_call(run, monkeypatch):
    monkeypatch.setattr(auth.Line, "takes", staticmethod(REAL_RULE))      # only https:// addresses are kept open
    srv, agent = run(bash(1), [say("Done.")])
    assert agent.run() == 0
    assert srv.seen == [1, 2]


def test_a_connection_closed_or_idle_for_long_meanwhile_is_replaced_without_a_retry(run, monkeypatch):
    def cut(handler):
        handler.stream(bash(1))
        handler.close_connection = True              # after the reply, without having said so in its headers

    srv, agent = run(cut, bash(2), bash(3), [say("Done.")])
    monkeypatch.setattr(agent, "_backoff", lambda *args, **kwargs: pytest.fail("this was no failed call"))
    agent.post_bash_hook = lambda command, rc, dur: len(srv.seen) == 2 and monkeypatch.setattr(auth.Line, "IDLE_S", 0)
    assert agent.run() == 0
    assert srv.seen == [1, 2, 3, 4]


def test_a_request_the_service_closed_on_instead_of_answering_goes_out_once_more(run, monkeypatch):
    def hang_up(handler):
        handler.connection.shutdown(socket.SHUT_RDWR)
        handler.close_connection = True

    srv, agent = run(bash(1), hang_up, [say("Done.")])
    monkeypatch.setattr(agent, "_backoff", lambda *args, **kwargs: pytest.fail("this was no failed call"))
    assert agent.run() == 0
    assert srv.seen == [1, 1, 2]


def test_a_new_connection_that_fails_is_left_to_the_retries(run):
    def hang_up(handler):
        handler.connection.shutdown(socket.SHUT_RDWR)
        handler.close_connection = True

    srv, agent = run(hang_up, [say("Done.")])
    retries = []
    agent.observer = lambda kind, data: retries.append(data) if kind == "retry" else None
    assert agent.run() == 0
    assert srv.seen == [1, 2] and len(retries) == 1


def test_a_reply_whose_body_does_not_end_or_an_error_leaves_no_connection_behind(run):
    def error(handler):
        body = b'{"error": {"message": "overloaded"}}'
        handler.send_response(503)
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)

    srv, agent = run(lambda handler: handler.stream(bash(1), end=b""), error, bash(2), [say("Done.")])
    t0 = time.monotonic()
    assert agent.run() == 0
    assert srv.seen == [1, 2, 3, 3] and time.monotonic() - t0 < 10


def test_cancel_cuts_a_call_on_a_kept_connection(run):
    arrived, release = threading.Event(), threading.Event()

    def stall(handler):
        arrived.set()
        release.wait(20)
        handler.close_connection = True

    srv, agent = run(bash(1), stall, [say("Later.")])
    agent.start()
    stopper = threading.Thread(target=lambda: arrived.wait(10) and agent.cancel(), daemon=True)
    stopper.start()
    t0 = time.monotonic()
    try:
        with pytest.raises(runtime.Cancelled):
            agent.submit("work")
        assert time.monotonic() - t0 < 5
        assert srv.seen == [1, 1] and agent.line._idle is None and agent.line._busy is None
        assert agent.submit("go on") == ("replied", "Later.")
    finally:
        release.set()
    assert srv.seen == [1, 1, 2] and meta(agent.h)["status"] == "idle"
