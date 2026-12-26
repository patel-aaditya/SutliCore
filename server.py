"""HTTP front end for agent-search/1. Every reply is JSON, whatever happens behind it."""
import argparse
import concurrent.futures as cf
import json
import os
import re
import signal
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import engine
import fetch
import work

WORK = cf.ThreadPoolExecutor(32, thread_name_prefix="call")
DEADLINE = {"/find": 16.0, "/inspect": 16.0, "/open": 16.0}       # the benchmark hangs up at 20
LOG = os.environ.get("REQUEST_LOG", os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs", "requests.jsonl"))
_log_lock = threading.Lock()


def log(path, body, status, ms, data):
    """One line per call: what was asked, how long it took, what went back. The account is never written, only that there was one."""
    if not LOG:
        return
    try:
        row = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "path": path, "status": status, "ms": round(ms), "bytes": len(data)}
        if isinstance(body, dict):
            row.update({k: body[k] for k in ("query", "role", "freshness", "source", "url", "slice_id") if body.get(k) is not None})
            row["account"] = bool(body.get("account"))
            acct = body.get("account") if isinstance(body.get("account"), dict) else {}
            held = [v for v in acct.values() if isinstance(v, str)]
            held += [x for v in held for x in re.split(r"[;=\s]+", v)]
            for secret in sorted({v for v in held if len(v) > 3}, key=len, reverse=True):
                row = json.loads(json.dumps(row).replace(json.dumps(secret)[1:-1], "***"))
                data = data.replace(secret.encode(), b"***")
        row["reply"] = data[:3000].decode("utf-8", "replace")
        with _log_lock:
            os.makedirs(os.path.dirname(LOG), exist_ok=True)
            with open(LOG, "a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception:
        pass                                            # a full disk must not cost an answer
LIMITS = {"/find": 65536, "/inspect": 65536, "/open": 262144}


class Bad(Exception):
    pass


def _str(b, k, empty=False):
    v = b.get(k)
    if not isinstance(v, str) or not (empty or v.strip()):
        raise Bad(f"'{k}' must be a non-empty string.")
    return v


def dispatch(path, b, partial):
    if b.get("contract") != "agent-search/1":
        raise Bad("contract must be 'agent-search/1'.")
    acct = b.get("account")
    if acct is not None and not isinstance(acct, dict):
        raise Bad("'account' must be an object.")
    if path == "/find":
        role, fresh, src = b.get("role"), b.get("freshness"), b.get("source")
        if role is not None and not isinstance(role, str):
            raise Bad("'role' must be a string or null.")
        days = None
        if fresh is not None:
            days = fresh.get("max_age_days") if isinstance(fresh, dict) else None
            if not isinstance(days, int) or isinstance(days, bool) or days < 1:
                raise Bad("'freshness' must be null or {max_age_days: positive integer}.")
        if src is not None and not (isinstance(src, dict) and isinstance(src.get("search_url"), str)):
            raise Bad("'source' must be {search_url: string}.")
        return engine.find(_str(b, "query"), role, days, src["search_url"] if src else None, acct, partial)
    if path == "/inspect":
        return engine.inspect(_str(b, "url"), _str(b, "query", empty=True), acct)
    return engine.open_slice(_str(b, "url"), _str(b, "slice_id"), acct)


def fit(path, reply):
    """Serialise within the contract's byte limit, shedding the least relevant tail first."""
    enc = lambda: json.dumps(reply, ensure_ascii=False).encode("utf-8", "replace")
    data, lim = enc(), LIMITS.get(path, 65536) - 256
    while len(data) > lim:
        key = {"/find": "results", "/inspect": "outline"}.get(path)
        if key and len(reply.get(key, ())) > 1:
            reply[key] = reply[key][: max(1, int(len(reply[key]) * lim / len(data) * 0.95))]
        elif path == "/open" and reply.get("content"):
            reply["content"] = reply["content"][: int(len(reply["content"]) * lim / len(data) * 0.95)]
        else:
            return json.dumps({"error": {"code": "internal", "message": "Reply too large."}}).encode()
        data = enc()
    return data


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "agent-search"
    timeout = 30
    asked, began = None, 0.0

    def log_message(self, *a):
        pass

    def reply(self, status, body):
        log(self.path[:40], self.asked, status, 1000 * (time.monotonic() - self.began), body)
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def fail(self, status, code, message):
        self.reply(status, json.dumps({"error": {"code": code, "message": str(message)[:300]}}).encode())

    def do_GET(self):
        self.asked, self.began = None, time.monotonic()
        self.fail(405, "unsupported", "Use POST /find, /inspect or /open.")

    do_PUT = do_DELETE = do_GET

    def do_POST(self):
        path = self.path.split("?")[0].rstrip("/")
        partial, self.asked, self.began = {}, None, time.monotonic()
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n > 1_000_000 or n < 0:
                self.close_connection = True
                return self.fail(413, "unsupported", "Request too large.")
            raw = self.rfile.read(n)
            if path not in LIMITS:
                return self.fail(404, "unsupported", "Unknown path.")
            try:
                body = json.loads(raw)
            except ValueError:
                raise Bad("Body must be JSON.")
            if not isinstance(body, dict):
                raise Bad("Body must be a JSON object.")
            self.asked = body
            job = WORK.submit(dispatch, path, body, partial)
            try:
                out = job.result(timeout=DEADLINE[path])
            except (Bad, engine.EngineError, fetch.FetchError):
                raise
            except Exception as e:                      # late or broken: what is known so far beats an error
                if not partial.get("results"):
                    raise
                print(f"{path} fell back: {type(e).__name__}", file=sys.stderr)
                out = {"results": partial["results"]}
            self.reply(200, fit(path, out))
        except Bad as e:
            self.fail(400, "unsupported", e)
        except (engine.EngineError, fetch.FetchError) as e:
            self.fail(200, e.code, e)
        except cf.TimeoutError:
            self.fail(200, "internal", "The page took too long to process.")
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception as e:
            print(f"{path} failed: {type(e).__name__}", file=sys.stderr)     # never the request: it may hold an account
            self.fail(200, "internal", "Unexpected failure.")


def _quit(*_):
    """Stop now: neither the workers nor downloads in flight are worth waiting for."""
    try:
        work.stop()
    finally:
        os._exit(0)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8787)
    srv = Server(("127.0.0.1", ap.parse_args().port), Handler)
    work.start()
    signal.signal(signal.SIGTERM, _quit)
    srv.serve_forever()
