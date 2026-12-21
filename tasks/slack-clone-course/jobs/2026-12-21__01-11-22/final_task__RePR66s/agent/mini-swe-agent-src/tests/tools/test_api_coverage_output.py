"""The timeout summary line and the one retry after a timeout in `api_coverage`."""

import socket
import sys
import threading
import time

from minisweagent.tools import api_coverage as ac


def test_timeouts_are_one_line_and_rules_stay_visible(monkeypatch, capsys):
    monkeypatch.setenv("MSWEA_API_COVERAGE", "1")
    monkeypatch.setattr(sys, "argv", ["api_coverage"])
    ac.results.clear()
    for i in range(6):
        ac.record("Auth", "DOWN", f"POST /r{i}", "no answer on :8000 (TimeoutError: timed out)")
    ac.record("Rules: mentions", "WRONG", "rule: @channel", "mentions [], want [2, 3]")
    monkeypatch.setattr(ac, "check_cluster", lambda: False)
    monkeypatch.setattr(ac, "skip", lambda *a, **k: None)
    ac.main()
    out = capsys.readouterr().out
    assert out.count("DOWN     ") == 1 and "[timeouts] 6 probes" in out
    assert "rule: @channel -- mentions [], want [2, 3]" in out


def test_get_is_tried_twice_after_a_timeout(monkeypatch):
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(5)
    port = srv.getsockname()[1]
    hits = []

    def serve():
        for n in range(2):
            c, _ = srv.accept()
            hits.append(n)
            if n == 1:  # the second try gets an answer
                c.recv(4096)
                c.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}")
            else:
                time.sleep(3.5)
            c.close()

    threading.Thread(target=serve, daemon=True).start()
    monkeypatch.setattr(ac, "DEADLINE", time.time() + 60)
    status, _, _, _ = ac.http("GET", "/api/health", port=port)
    assert status == 200 and len(hits) == 2


def test_post_is_not_repeated(monkeypatch):
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(5)
    port = srv.getsockname()[1]
    monkeypatch.setattr(ac, "DEADLINE", time.time() + 60)
    status, _, _, text = ac.http("POST", "/api/channels", {"a": 1}, port=port)
    assert status == 0 and "tried twice" not in text


def test_event_rules_are_skipped_not_dropped_when_the_socket_is_dead(monkeypatch):
    from minisweagent.tools import contract_probes as cp

    ac.results.clear()
    monkeypatch.setattr(ac, "ws_connect", lambda *a, **k: (_ for _ in ()).throw(OSError("refused")))
    cp.check_events(ac, 1, 2, "tok", 3)
    assert [r[1] for r in ac.results if r[0] == "Rules: events"] == ["SKIPPED"] * 4
