"""Parsing large pages in worker processes, so parallel calls do not queue behind one interpreter lock."""
import concurrent.futures as cf
import multiprocessing as mp
import os
import signal
import threading
import time

import parse
import pdf

BIG = 60_000
_pool, _lock = None, threading.Lock()


def _init(server):
    """Workers must never outlive the server, however it ends."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)

    def watch():
        while True:
            time.sleep(1)
            try:
                os.kill(server, 0)
            except OSError:
                os._exit(0)
    threading.Thread(target=watch, daemon=True).start()


def start():
    global _pool
    with _lock:
        if _pool is None:
            os.environ.setdefault("PYTHONWARNINGS", "ignore::UserWarning:multiprocessing.resource_tracker")
            if os.name == "nt":
                ctx = mp.get_context("spawn")
            else:
                ctx = mp.get_context("forkserver")
                ctx.set_forkserver_preload(["parse", "pdf"])
            _pool = cf.ProcessPoolExecutor(max(2, min(6, (os.cpu_count() or 2) - 1)), mp_context=ctx, initializer=_init, initargs=(os.getpid(),))
            for _ in range(6):
                _pool.submit(parse.parse, "<p>warm</p>")
    return _pool


def stop():
    if _pool is not None:
        _pool.kill_workers()


def parse_html(text, css=""):
    if len(text) < BIG or _pool is None:
        return parse.parse(text, css)
    try:
        return _pool.submit(parse.parse, text, css).result(timeout=12)
    except (cf.BrokenExecutor, cf.TimeoutError, RuntimeError, OSError):
        return parse.parse(text, css)


def pdf_pages(body):
    if len(body) < BIG or _pool is None:
        return pdf.pages(body)
    try:
        return _pool.submit(pdf.pages, body).result(timeout=12)
    except (cf.BrokenExecutor, cf.TimeoutError, RuntimeError, OSError):
        return pdf.pages(body)
