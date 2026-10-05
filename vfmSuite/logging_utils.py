"""VFM Suite logging.

Console output is a professional, batch-grouped log with no emoji or pictographs.
Every line carries the full date and time, the PC name and its IP address:

    ----- BATCH-20260929-485102 ------------------------------------------
      |- 2026-10-05 10:23:12 +0.0s    PC01/10.0.0.5  INFO   moved to PROCESSING for T24 submission
      |- 2026-10-05 10:23:19 +7.1s    PC01/10.0.0.5  WARN   result file not available yet ... attempt=1
      '- 2026-10-05 10:24:52 +100.4s  PC01/10.0.0.5  INFO   COMPLETED ok=119 failed=0

         2026-10-05 10:24:41          PC01/10.0.0.5  ERROR  tasks   cannot connect to T24 server
                                                            Caused by TimeoutError
                                                            at t24_integration.py:311 in _get_ssh_client

Web requests are shown as a zebra-striped ledger: a blue header bar, a running request
number, a level badge, a colored method, a status code with a readable phrase, a
right-aligned duration, a path with the app name, ids, last segment and query string
styled apart, and the client as NAME/IP (reverse DNS, cached). Warning rows get an amber tint and error rows a
red tint so problems stand out. By default the host and date are shown once in the table
title and each row carries the time only, so the table is exactly 120 columns wide:

    ----- web requests  PC01/10.0.0.5  2026-10-05 ---------------------------------------------------
        #  TIME      LEVEL   METHOD  STATUS              TIME  PATH                           CLIENT
        2  10:25:11   INFO   POST    200 OK             1.41s  /ajax/                         PC01/127.0.0.1
        3  10:25:12   INFO   GET     200 OK             230ms  /vfmBatchProcessi...ns/batch/  PC01/127.0.0.1
        4  10:25:12   INFO   WS      connected                 /ws/vfmBatchProce.../batches/  PC07/10.0.0.21

On narrower consoles the table drops the CLIENT column and the path column shrinks, so
rows stay on one line. Set VFM_LOG_WEB_DATE=1 to show the full date in every row when the
console is wide enough.

Celery worker and beat get their own start-up blocks and summaries:

    ----- VFM Suite worker -------------------------------------------------
      Host          PC01
      IP address    10.0.0.5
      Process       pid 4120
      Node          celery@PC01
      Broker        amqp://vfm:****@localhost:5672//
      Pool          prefork (concurrency 4)
      Queues        celery, t24
      Tasks         6 registered: submit_batch, poll_results, ...

    ----- VFM Suite beat ---------------------------------------------------
      Scheduler     PersistentScheduler
      SCHEDULED TASK       TASK              RUNS
      poll-t24-results     poll_results      every 30.00 seconds

    2026-10-05 10:30:00       PC01/10.0.0.5  INFO   beat   due task poll-t24-results -> poll_results

(The real output uses box-drawing lines and colors instead of the plain text shown above.)

What this module provides
-------------------------
* Console handler: batch tree, elapsed time per batch, aligned columns,
  long lines shortened, Celery task ids removed, repeated messages collapsed.
* Date, time, host name and IP on every console line and every file line.
* Web request lines (HTTP and WebSocket) parsed into a zebra ledger with row number,
  level badge, method, status, duration, path and client columns, with status and
  duration coloring. Static files and WebSocket handshakes are hidden on the console
  (the log file keeps them). The running request number and the open-table state are
  shared by all gunicorn workers.
* AccessLogMiddleware (bottom of this file): ASGI middleware that times every HTTP
  request and logs WebSocket connect/disconnect, so the ledger works under
  gunicorn + uvicorn exactly as it did under Daphne.
* gunicorn settings (bottom of this file): start gunicorn with
  `-c python:vfmSuite.logging_utils` to use them.
* File logging: full untruncated messages and tracebacks in logs/vfm.log,
  plus a WARNING-and-above file, logs/vfm.error.log. Each file line has
  date, time, level, host, IP, pid, client IP, batch ref and logger name.
* Redaction of passwords, tokens and secrets in every output, and removal of the terminal
  color codes Daphne adds to request lines.
* Batch cards (bordered summary panels) for PROCESSING, COMPLETED and FAILED.
* Celery worker start-up banner (node, broker, pool, queues, tasks), Celery beat start-up
  banner with the schedule table, readable beat dispatch lines, slow task and retry
  warnings, and a session summary when the worker or beat stops.
* Session counters are shared between Celery pool processes, so the summary is correct
  with the prefork pool as well.
* Event helpers used by the batch code:

      from vfmSuite import logging_utils as ev
      started = ev.processing(ref)
      ev.built(ref, rows)
      ev.uploaded(ref, csv_name, rows, size_bytes, started)

Environment variables (all optional)
------------------------------------
VFM_LOG_LEVEL        root log level, default INFO (set DEBUG to see debug lines
                     and WebSocket handshakes)
VFM_LOG_MAX_CHARS    maximum characters per console line, default 240
VFM_LOG_CONSOLE_WIDTH
                     width used for console formatting, default 180 (minimum 90).
                     120 gives the compact web ledger exactly one line per request.
VFM_LOG_FORCE_COLOR set to 1 to emit ANSI colors when stdout is not a TTY
VFM_LOG_DIR          directory for log files, default <project>/logs
VFM_LOG_COLOR        set to 0 to disable colors (NO_COLOR is also honored)
VFM_LOG_REDACT       set to 0 to disable secret masking, default on
VFM_LOG_QUIET_PATHS  comma-separated path prefixes hidden from the console
                     unless the response is 4xx/5xx,
                     default /static/,/media/,/favicon.ico
VFM_LOG_PATH_WIDTH   maximum characters of a request path on the console, default 64
                     (it shrinks automatically to fit the console width)
VFM_LOG_WEB_HEADER   set to 0 to hide the column header above web request tables
VFM_LOG_WEB_DATE     set to 1 to show the full date in every web row instead of
                     once in the table title, default off
VFM_LOG_ZEBRA        set to 0 to turn off the alternating row shading, default on
VFM_LOG_RESOLVE_CLIENTS
                     set to 0 to show only the client IP instead of NAME/IP, default on
VFM_LOG_RESOLVE_TIMEOUT_MS
                     longest wait in milliseconds for a first-time client name lookup,
                     default 400 (answers are cached, so later requests never wait)
VFM_LOG_SHOW_HOST    set to 0 to hide the host/IP column on the console
                     (the log files always keep it), default on
VFM_LOG_TASKS        set to 1 to log every finished Celery task, default off
                     (failures and retries are always shown)
VFM_LOG_SLOW_TASK    seconds after which a finished task is reported as slow, default 30
VFM_LOG_IP           force the IP address shown in the logs (useful when the
                     server has several network cards, or inside Docker)
VFM_LOG_HOST         force the PC name shown in the logs (useful inside Docker)
"""

import asyncio
import atexit
import logging
import logging.config
import os
import re
import socket
import sys
import threading
import time
import traceback
import warnings
from http import HTTPStatus
from pathlib import Path

from rich import box
from rich.console import Console
from rich.padding import Padding
from rich.panel import Panel
from rich.rule import Rule
from rich.table import Table
from rich.text import Text

# Paramiko's TripleDES deprecation notice is harmless start-up noise.
warnings.filterwarnings("ignore", message=r".*TripleDES.*")


# ------------------------------------------------------------------ configuration
def _env_flag(name, default=True):
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() not in {"", "0", "false", "no", "off"}


def _env_int(name, default, minimum=0):
    try:
        return max(minimum, int(os.environ.get(name, default)))
    except (TypeError, ValueError):
        return default


def _env_level(name, default="INFO"):
    value = (os.environ.get(name) or default).strip().upper()
    return value if isinstance(logging.getLevelName(value), int) else default


LOG_LEVEL = _env_level("VFM_LOG_LEVEL")
MAX_CONSOLE_CHARS = _env_int("VFM_LOG_MAX_CHARS", 240, minimum=80)
CONSOLE_WIDTH = _env_int("VFM_LOG_CONSOLE_WIDTH", 180, minimum=90)
USE_COLOR = _env_flag("VFM_LOG_COLOR", True) and "NO_COLOR" not in os.environ
FORCE_COLOR = _env_flag("VFM_LOG_FORCE_COLOR", False)
REDACT_SECRETS = _env_flag("VFM_LOG_REDACT", True)

QUIET_PATHS = tuple(
    p.strip()
    for p in (os.environ.get("VFM_LOG_QUIET_PATHS") or "/static/,/media/,/favicon.ico").split(",")
    if p.strip()
)
PATH_WIDTH = _env_int("VFM_LOG_PATH_WIDTH", 64, minimum=30)
WEB_HEADER = _env_flag("VFM_LOG_WEB_HEADER", True)
ZEBRA = _env_flag("VFM_LOG_ZEBRA", True)
WEB_FULL_DATE = _env_flag("VFM_LOG_WEB_DATE", False)  # 1 = date in every row instead of once in the title
RESOLVE_CLIENTS = _env_flag("VFM_LOG_RESOLVE_CLIENTS", True)
CLIENT_NAMES = {
    ip.strip(): name.strip()
    for ip, _, name in (p.partition("=") for p in (os.environ.get("VFM_LOG_CLIENT_NAMES") or "").split(","))
    if ip.strip() and name.strip()
}
RESOLVE_TIMEOUT = _env_int("VFM_LOG_RESOLVE_TIMEOUT_MS", 400, minimum=50) / 1000.0
LOG_TASKS = _env_flag("VFM_LOG_TASKS", False)
SLOW_TASK_SECONDS = _env_int("VFM_LOG_SLOW_TASK", 30, minimum=1)
SHOW_HANDSHAKE = logging.getLevelName(LOG_LEVEL) <= logging.DEBUG


def _local_ip():
    """Outbound IP of this machine (no packet is actually sent)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            return s.getsockname()[0]
    except OSError:
        try:
            return socket.gethostbyname(socket.gethostname())
        except OSError:
            return "127.0.0.1"


HOSTNAME = os.environ.get("VFM_LOG_HOST") or socket.gethostname()
LOCAL_IP = os.environ.get("VFM_LOG_IP") or _local_ip()
HOST_TAG = f"{HOSTNAME}/{LOCAL_IP}"
SHOW_HOST = _env_flag("VFM_LOG_SHOW_HOST", True)
STAMP_FMT = "%Y-%m-%d %H:%M:%S"
STAMP_WIDTH = 19  # len("2026-10-05 10:23:12")
TIME_FMT = "%H:%M:%S"
TIME_WIDTH = 8    # len("10:23:12")

LOG_DIR = Path(os.environ.get("VFM_LOG_DIR") or Path(__file__).resolve().parent.parent / "logs")
LOG_DIR.mkdir(parents=True, exist_ok=True)
LOG_FILE = LOG_DIR / "vfm.log"
ERROR_LOG_FILE = LOG_DIR / "vfm.error.log"

for _stream in (sys.stdout, sys.stderr):  # Windows: allow box-drawing characters
    try:
        _stream.reconfigure(encoding="utf-8")
    except Exception:
        pass

console = Console(
    width=CONSOLE_WIDTH,
    force_terminal=True if FORCE_COLOR and USE_COLOR else None,
    highlight=False,
    no_color=not USE_COLOR,
)


# ------------------------------------------------------------------ styling
# level name -> (console tag, tag style)
_LEVELS = {
    "DEBUG": ("DEBUG", "dim"),
    "INFO": ("INFO", "green"),
    "WARNING": ("WARN", "yellow"),
    "ERROR": ("ERROR", "bold red"),
    "CRITICAL": ("CRIT", "bold red"),
}
_BODY_STYLE = {"DEBUG": "dim", "INFO": "", "WARNING": "yellow", "ERROR": "red", "CRITICAL": "bold red"}

# Web table: level badge, header bar, zebra stripe and problem-row tints.
_PILL = {
    "DEBUG": "black on grey50",
    "INFO": "black on green",
    "WARNING": "black on yellow",
    "ERROR": "bold white on red",
    "CRITICAL": "bold white on red",
}
_HEADER_STYLE = "bold white on #1f4e8c"
_ZEBRA_STYLE = "on grey11"
_ROW_TINT = {"WARNING": "on #2f2710", "ERROR": "on #3a1015", "CRITICAL": "on #3a1015"}

# colors for the logger-name column of general lines
_ORIGIN_STYLE = {"beat": "bold magenta", "worker": "bold cyan"}
_ORIGIN_NAMES = {"gunicorn.error": "gunicorn", "uvicorn.error": "uvicorn"}
_ROLE_STYLE = {"worker": "cyan", "beat": "magenta"}

# Applied in order; later patterns win where they overlap.
HIGHLIGHTS = [
    (re.compile(r"\b\d[\d,.:]*\b"), "bright_cyan"),
    (re.compile(r"\b\w+(?==)"), "blue"),
    (re.compile(r"\b[\w\-]+\.(?:csv|txt)\b", re.I), "cyan"),
    (re.compile(r"->"), "dim"),
    (re.compile(r"\bdue task\b"), "bold magenta"),
    (re.compile(r"\b(?:APPROVED|COMPLETED|SUCCESS(?:FUL)?|submitted|uploaded|reachable|sent)\b", re.I),
     "bold green"),
    (re.compile(r"\b(?:PROCESSING|PENDING|retry|not available yet|waiting|slow)\b", re.I), "bold yellow"),
    (re.compile(r"\b(?:FAILED|FAILURE|ERROR|timeout|unreachable|DoesNotExist|expired)\b", re.I), "bold red"),
    (re.compile(r"\bFT\d+\w*"), "green"),
    (re.compile(r"BATCH-\d{8}-\d+"), "bold magenta"),
]

_BATCH_RE = re.compile(r"BATCH-\d{8}-\d+")
# Daphne / Django wrap request lines in terminal color codes; strip them before parsing.
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
# "Task vfmBatchProcessing.tasks.foo[0ab6889c-...]" -> "Task foo"
_TASK_ID_RE = re.compile(r"Task (?:[\w.]+\.)?(\w+)\[[0-9a-fA-F-]{36}\]")
# "Scheduler: Sending due task poll-results (vfm.tasks.poll_results)"
_BEAT_SENT_RE = re.compile(r"^Scheduler: Sending due task (?P<name>.+?) \((?P<task>[^()]+)\)$")
_SECRET_RE = re.compile(
    r"(?i)\b([\w.-]*(?:password|passwd|pwd|secret|token|api[_-]?key|authorization))"
    r"(\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|\S+)"
)

# "HTTP GET /path?x=1 200 [0.13, 127.0.0.1:50392]"  /  "WebSocket REJECT /ws/x/ [127.0.0.1:50399]"
# The client may be IPv6 too: "HTTP GET /x 200 [0.1, [::1]:50399]".
_WEB_RE = re.compile(
    r"^(?P<proto>HTTP|WebSocket) (?P<verb>[A-Z]+) (?P<path>\S+)"
    r"(?: (?P<status>\d{3}))?"
    r" \[(?:(?P<secs>[\d.]+), )?(?:u=(?P<user>[^,\]\s]+), )?(?P<client>.+)\]$"
)
# Uvicorn default and configured access logger formats:
# 172.18.0.8:34970 - "GET /path?x=1 HTTP/1.1" 200
# [05/Oct/2026:10:08:00 +0000] 172.18.0.8:34970 "GET /path HTTP/1.1" 200 1234us 512b
_UVICORN_WEB_RE = re.compile(
    r'^(?:\[[^]]+\]\s+)?(?P<client>\S+)(?:\s+-)?\s+'
    r'"(?P<verb>[A-Z]+) (?P<path>\S+) HTTP/(?P<http_version>[^"]+)" '
    r'(?P<status>\d{3})'
    r'(?:\s+(?P<duration>\d+(?:\.\d+)?)(?P<duration_unit>us|ms|s))?'
    r'(?:\s+\d+b)?$'
)
_UUID_RE = re.compile(
    r"\b([0-9a-fA-F]{8})-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_WS_STYLE = {"CONNECT": "green", "REJECT": "yellow", "DISCONNECT": "dim", "HANDSHAKING": "dim"}
_WS_LABEL = {"CONNECT": "connected", "REJECT": "rejected", "DISCONNECT": "closed", "HANDSHAKING": "handshake"}
_METHOD_STYLE = {
    "GET": "bold cyan", "POST": "bold yellow", "PUT": "bold magenta", "PATCH": "bold magenta",
    "DELETE": "bold red", "HEAD": "dim", "OPTIONS": "dim", "WS": "bold bright_blue",
}
# shorter phrases than http.HTTPStatus so the status column stays narrow
_STATUS_SHORT = {
    401: "Unauthorized", 405: "Not Allowed", 413: "Too Large", 422: "Unprocessable",
    429: "Too Many Req.", 500: "Server Error", 502: "Bad Gateway", 503: "Unavailable",
    504: "Timeout", 301: "Moved", 307: "Temp Redirect", 308: "Perm Redirect",
}

# Web table column widths.
W_NUM = 4              # running request number
W_LEVEL = 7            # " INFO  " badge
W_SOURCE = 8           # "web" / "ws"
W_METHOD = 8
W_STATUS = 17
W_DURATION = 7
W_CLIENT = 30           # "VMWI-HO-MRK003/10.165.252.49"
W_PATH_MIN = 16
_WEB_INDENT = 1
WEB_HEADER_EVERY = 40  # repeat the column header after this many rows


# ------------------------------------------------------------------ text helpers
def redact(text):
    """Mask values that follow password/secret/token style keys."""
    return _SECRET_RE.sub(r"\1\2********", text)


def _redact_url(url):
    """Hide the password inside a broker URL: amqp://user:pass@host -> amqp://user:****@host."""
    return re.sub(r"(://[^:/@\s]+:)[^@/\s]+@", r"\1****@", str(url))


def _shorten(text, limit):
    if len(text) <= limit:
        return text
    cut = limit - 1
    return text[:cut].rstrip() + f"... (+{len(text) - cut} chars, full text in {LOG_FILE.name})"


def _fmt_elapsed(seconds):
    if seconds < 60:
        return f"+{seconds:.1f}s"
    return f"+{int(seconds // 60)}m{int(seconds % 60):02d}s"


def _status_style(code):
    if code >= 500:
        return "bold red"
    if code >= 400:
        return "yellow"
    if code >= 300:
        return "cyan"
    return "green"


def _fmt_duration(secs):
    return f"{secs * 1000:.0f}ms" if secs < 1 else f"{secs:.2f}s"


def _duration_style(secs):
    if secs >= 3:
        return "bold red"
    if secs >= 1:
        return "yellow"
    return "dim"


def _failure_site(tb):
    """Return 'file.py:123 in function' for the innermost traceback frame."""
    try:
        frames = traceback.extract_tb(tb)
    except Exception:
        return ""
    if not frames:
        return ""
    last = frames[-1]
    return f"{Path(last.filename).name}:{last.lineno} in {last.name}"


def _exception_detail(record, text):
    """Two short lines for the console; the full traceback stays in the log file."""
    if not record.exc_info or not record.exc_info[0]:
        return None
    exc_type, exc, tb = record.exc_info
    first = (str(exc).strip().splitlines() or [""])[0][:200]
    label = exc_type.__name__ if (not first or first in text) else f"{exc_type.__name__}: {first}"
    detail = Text()
    detail.append(f"\nCaused by {label}", style="red")
    site = _failure_site(tb)
    if site:
        detail.append(f"\nat {site}", style="dim")
    return detail


def _host_text():
    """Host/IP column for console lines (empty when VFM_LOG_SHOW_HOST=0)."""
    return Text(f"{HOST_TAG}  ", style="dim magenta") if SHOW_HOST else Text("")


# ---- web request helpers
def _client_ip(client):
    """'127.0.0.1:50392' -> '127.0.0.1', '[::1]:5000' -> '[::1]' (the port is dropped)."""
    host, sep, port = client.rpartition(":")
    return host if sep and port.isdigit() else client


class _ClientResolver:
    """Turns a client address into NAME/IP (for example VMWI-HO-MRK003/10.165.252.49).

    Reverse DNS runs in a short-lived background thread and every answer is cached, so a
    slow or missing DNS record can delay only the first request from a new address (by at
    most VFM_LOG_RESOLVE_TIMEOUT_MS) and never blocks the server afterwards. Addresses
    that cannot be resolved are shown as the plain IP and retried after a few minutes.
    """

    OK_TTL = 3600
    MISS_TTL = 300

    def __init__(self):
        self._lock = threading.Lock()
        self._cache = {}    # ip -> (name, expires_at)
        self._pending = {}  # ip -> lookup thread

    def parts(self, client):
        """Return (name, ip); name is '' when it is unknown or lookups are turned off."""
        ip = _client_ip(client)
        return (self._name(ip.strip("[]")) if RESOLVE_CLIENTS else ""), ip

    def label(self, client):
        name, ip = self.parts(client)
        return f"{name}/{ip}" if name else ip

    def _name(self, ip):
        if ip in CLIENT_NAMES:

            return CLIENT_NAMES[ip]
        if ip in ("127.0.0.1", "::1", "localhost") or ip == LOCAL_IP:
            return HOSTNAME
        now = time.time()
        with self._lock:
            hit = self._cache.get(ip)
            if hit and hit[1] > now:
                return hit[0]
            thread = self._pending.get(ip)
            if thread is None:
                thread = threading.Thread(target=self._lookup, args=(ip,), daemon=True)
                self._pending[ip] = thread
                thread.start()
        thread.join(RESOLVE_TIMEOUT)
        with self._lock:
            hit = self._cache.get(ip)
        return hit[0] if hit else ""

    def _lookup(self, ip):
        name = ""
        try:
            host = socket.gethostbyaddr(ip)[0]
            if host and not re.fullmatch(r"[\d.:]+", host):
                name = host.split(".")[0].upper()[:20]
        except (OSError, UnicodeError):
            pass
        with self._lock:
            ttl = self.OK_TTL if name else self.MISS_TTL
            self._cache[ip] = (name, time.time() + ttl)
            self._pending.pop(ip, None)
            if len(self._cache) > 2000:
                self._cache.pop(next(iter(self._cache)))


_clients = _ClientResolver()


def _status_text(code):
    """'200 OK' with the code in the status color and the phrase dimmed, padded to W_STATUS."""
    style = _status_style(code)
    try:
        phrase = _STATUS_SHORT.get(code) or HTTPStatus(code).phrase
    except ValueError:
        phrase = ""
    cell = Text(str(code), style=style)
    if phrase:
        cell.append(" " + phrase, style="dim " + style.replace("bold ", ""))
    cell.truncate(W_STATUS, overflow="ellipsis", pad=True)
    return cell


_PATH_DIM_RE = re.compile(
    r"\b[0-9a-f]{8}\.\.\.|\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}|\b\d{4,}\b")


def _path_text(path, query, width):
    """Request path with app name, ids, last segment and query string styled apart, padded to width."""
    shown = path + ("?" + query if query else "")
    if len(shown) > width:
        head = (width - 3) * 2 // 3
        shown = shown[:head] + "..." + shown[len(shown) - (width - 3 - head):]
    text = Text(shown)
    cut = shown.find("?")
    base = shown if cut == -1 else shown[:cut]
    app = re.match(r"/[^/]+", base)
    if app and app.end() < len(base):
        text.stylize("cyan", 0, app.end())  # /vfmBatchProcessing
    text.highlight_regex(_PATH_DIM_RE, "dim")  # ids
    if cut != -1:
        text.stylize("dim", cut, len(shown))  # ?query=string
    last = re.search(r"([^/]+)/?$", base)
    if last:
        text.stylize("bold", last.start(1), last.end(1))
    text.truncate(width, pad=True)
    return text


def _web_layout():
    """Return (full_stamp, show_host, show_source, show_client, path_width).

    Default is the compact ledger: time only, host and date once in the table title.
    At console width 120 the row is exactly 120 wide:
        1+4+2 + 10 + 8 + 8+17+7 + 2 + 29 + 2+30 = 120
    """
    base = _WEB_INDENT + W_NUM + 2 + W_LEVEL + 1 + W_METHOD + W_STATUS + W_DURATION + 2
    client = 2 + W_CLIENT
    full_stamp = WEB_FULL_DATE
    stamp = (STAMP_WIDTH if full_stamp else TIME_WIDTH) + 2
    room = console.width - base - stamp - client
    if room < W_PATH_MIN and full_stamp:        # no room for the date
        full_stamp, stamp = False, TIME_WIDTH + 2
        room = console.width - base - stamp - client
    show_client = room >= W_PATH_MIN
    if not show_client:                         # very narrow: drop the client column
        room = console.width - base - stamp
    return full_stamp, False, False, show_client, max(W_PATH_MIN, min(PATH_WIDTH, room))


# ------------------------------------------------------------------ filters
class RedactFilter(logging.Filter):
    """Strips color codes and masks secrets in file output (the console handler does its own)."""

    def filter(self, record):
        try:
            text = _ANSI_RE.sub("", record.getMessage())
            if REDACT_SECRETS:
                text = redact(text)
            record.msg = text
            record.args = ()
        except Exception:
            pass
        return True


class ContextFilter(logging.Filter):
    """Adds batch, hostname, ip, pid-friendly client fields to every file record."""

    def filter(self, record):
        try:
            msg = _ANSI_RE.sub("", record.getMessage())
        except Exception:
            msg = ""
        match = _BATCH_RE.search(msg)
        record.batch = match.group(0) if match else "-"
        record.hostname = HOSTNAME
        record.ip = LOCAL_IP
        web = _WEB_RE.match(msg)
        record.client = _clients.label(web["client"]) if web else "-"
        return True


# ------------------------------------------------------------------ session statistics
class _Stats:
    """Counters for the current process tree, reported when the worker or beat stops.

    The counters live in shared memory when possible, so increments made inside
    Celery pool processes (prefork) are visible to the parent that prints the summary.
    """

    NAMES = ("submitted", "completed", "failed_submissions", "rows_ok", "rows_failed",
             "tasks_run", "tasks_failed", "tasks_retried", "beat_sent")

    def __init__(self):
        self._lock = threading.Lock()
        self.started_at = time.time()
        self._local = dict.fromkeys(self.NAMES, 0)
        try:
            import multiprocessing
            self._shared = {name: multiprocessing.Value("q", 0) for name in self.NAMES}
        except Exception:
            self._shared = None

    def bump(self, name, amount=1):
        if self._shared is not None and name in self._shared:
            counter = self._shared[name]
            with counter.get_lock():
                counter.value += amount
            return
        with self._lock:
            self._local[name] = self._local.get(name, 0) + amount

    def snapshot(self):
        if self._shared is not None:
            data = {name: counter.value for name, counter in self._shared.items()}
        else:
            with self._lock:
                data = dict(self._local)
        data["uptime_s"] = int(time.time() - self.started_at)
        return data


_stats = _Stats()


def stats():
    """Counters for this process: submitted, completed, failed_submissions, rows_ok, rows_failed,
    tasks_run, tasks_failed, tasks_retried, beat_sent, uptime_s."""
    return _stats.snapshot()


# ------------------------------------------------------------------ console state
class _RepeatGuard:
    """Collapses identical consecutive console messages into a counter."""

    LIMIT = 10

    def __init__(self):
        self.key = None
        self.suppressed = 0

    def seen(self, key):
        """Return (show, pending). pending is a repeat count that should be reported now."""
        if key == self.key:
            self.suppressed += 1
            if self.suppressed >= self.LIMIT:
                pending, self.suppressed = self.suppressed, 0
                return False, pending
            return False, 0
        pending, self.key, self.suppressed = self.suppressed, key, 0
        return True, pending

    def flush(self):
        pending, self.suppressed = self.suppressed, 0
        self.key = None
        return pending


class _SharedInt:
    """Integer shared between forked worker processes when possible."""

    def __init__(self):
        self._local = 0
        try:
            import multiprocessing
            self._v = multiprocessing.Value("q", 0)
        except Exception:
            self._v = None

    def get(self):
        return self._v.value if self._v is not None else self._local

    def set(self, n):
        if self._v is not None:
            self._v.value = n
        else:
            self._local = n

    def incr(self):
        if self._v is not None:
            with self._v.get_lock():
                self._v.value += 1
                return self._v.value
        self._local += 1
        return self._local


class _ConsoleState:
    """Which batch group / web table is open, when each batch was first seen, and repeat tracking."""

    def __init__(self):
        self.lock = threading.RLock()
        self.ref = None
        self.gap = False
        self.first_seen = {}
        self.guard = _RepeatGuard()
        # web ledger state is shared by all gunicorn workers: one table, one running number
        self._web_open = _SharedInt()
        self._web_rows = _SharedInt()
        self._web_total = _SharedInt()

    @property
    def web(self):
        return bool(self._web_open.get())

    @web.setter
    def web(self, value):
        self._web_open.set(1 if value else 0)

    @property
    def web_rows(self):
        return self._web_rows.get()

    @web_rows.setter
    def web_rows(self, value):
        self._web_rows.set(value)

    def next_number(self):
        return self._web_total.incr()

    def close_group(self):
        self.ref = None
        self.gap = False
        self.web = False

    def elapsed(self, ref, created):
        start = self.first_seen.setdefault(ref, created)
        if len(self.first_seen) > 200:
            self.first_seen.pop(next(iter(self.first_seen)))
        return max(0.0, created - start)

    def forget(self, ref):
        self.first_seen.pop(ref, None)


_state = _ConsoleState()

# Column layout shared by batch lines and general lines so timestamps line up.
_INDENT = 5           # width of "  |- " before the timestamp
_ELAPSED_WIDTH = 9    # the timestamp is followed by this much room for "+12.3s"
_HOST_COL = (len(HOST_TAG) + 2) if SHOW_HOST else 0
_MESSAGE_INDENT = _INDENT + STAMP_WIDTH + _ELAPSED_WIDTH + _HOST_COL + 7


class RichConsoleHandler(logging.Handler):
    """Batch-grouped console output. Full detail goes to the log files."""

    def emit(self, record):
        try:
            self._render(record)
        except Exception:
            self.handleError(record)

    def _render(self, record):
        text = _ANSI_RE.sub("", record.getMessage())
        if record.name == "celery.app.trace":
            text = _TASK_ID_RE.sub(r"Task \1", text)
        if REDACT_SECRETS:
            text = redact(text)
        text = _UUID_RE.sub(r"\1...", text)  # console only: user=d984e7cc... instead of the full uuid

        # beat dispatch lines are always shown (never collapsed) and counted for the summary
        collapse = True
        if record.name == "celery.beat":
            sent = _BEAT_SENT_RE.match(text)
            if sent:
                _stats.bump("beat_sent")
                text = f"due task {sent['name']} -> {sent['task'].rsplit('.', 1)[-1]}"
                collapse = False

        web = _WEB_RE.match(text)
        if web:
            self._render_web(record, web.groupdict())
            return

        uvicorn_web = _UVICORN_WEB_RE.match(text)
        if uvicorn_web:
            duration = uvicorn_web["duration"]
            duration_unit = uvicorn_web["duration_unit"]
            seconds_per_unit = {"us": 0.000001, "ms": 0.001, "s": 1.0}
            self._render_web(
                record,
                {
                    **uvicorn_web.groupdict(),
                    "proto": "HTTP",
                    "secs": (
                        str(float(duration) * seconds_per_unit[duration_unit])
                        if duration and duration_unit else None
                    ),
                },
            )
            return

        match = _BATCH_RE.search(text)
        ref = match.group(0) if match else None
        if ref:
            text = re.sub(rf"Batch {re.escape(ref)}:?\s*", "", text, count=1)
        text = _shorten(text, MAX_CONSOLE_CHARS)

        tag, tag_style = _LEVELS.get(record.levelname, (record.levelname[:5], "white"))
        body = Text(text, style=_BODY_STYLE.get(record.levelname, ""))
        for pattern, style in HIGHLIGHTS:
            body.highlight_regex(pattern, style)
        detail = _exception_detail(record, text)
        if detail:
            body.append_text(detail)

        stamp = time.strftime(STAMP_FMT, time.localtime(record.created))
        with _state.lock:
            if ref:
                self._print_batch_line(record, ref, text, body, tag, tag_style, stamp)
            else:
                self._print_general_line(record, text, body, tag, tag_style, stamp, collapse)

    # -- web lines ---------------------------------------------------------------
    def _render_web(self, record, m):
        proto, verb = m["proto"], m["verb"]
        is_ws = proto == "WebSocket"
        code = int(m["status"]) if m["status"] else None
        secs = float(m["secs"]) if m["secs"] else None
        path, _, query = m["path"].partition("?")

        # skip noise (static files, ws handshakes) unless it's an error; the log file still gets everything
        if is_ws and verb == "HANDSHAKING" and not SHOW_HANDSHAKE:
            return
        if any(path.startswith(p) for p in QUIET_PATHS) and not (code and code >= 400):
            return

        if code is not None:
            level = "ERROR" if code >= 500 else "WARNING" if code >= 400 else "INFO"
            status_cell = _status_text(code)
        else:
            level = "WARNING" if verb == "REJECT" else "INFO"
            status_cell = Text(_WS_LABEL.get(verb, verb.lower()), style=_WS_STYLE.get(verb, "dim"))
            status_cell.truncate(W_STATUS, overflow="ellipsis", pad=True)
        tag = _LEVELS[level][0]

        full_stamp, show_host, show_source, show_client, path_width = _web_layout()
        method = "WS" if is_ws else verb
        stamp = time.strftime(STAMP_FMT if full_stamp else TIME_FMT, time.localtime(record.created))

        with _state.lock:
            self._report_repeats(_state.guard.flush())
            if not _state.web:  # first row of a table: blank line, title rule, column header
                console.print()
                _state.gap = False
                _state.web, _state.web_rows = True, 0
                if WEB_HEADER:
                    self._print_web_header(title=True)
            elif WEB_HEADER and _state.web_rows and _state.web_rows % WEB_HEADER_EVERY == 0:
                console.print()
                self._print_web_header(title=False)
            _state.web_rows += 1
            number = _state.next_number()
            _state.ref = None

            line = Text()
            line.append(" " * _WEB_INDENT)
            line.append(str(number)[-W_NUM:].rjust(W_NUM), style="dim")
            line.append("  ")
            line.append(stamp + "  ", style="dim")
            if show_host:
                line.append_text(_host_text())
            line.append(f" {tag:<5} ", style=_PILL[level])
            line.append(" ")
            if show_source:
                line.append(f"{'ws' if is_ws else 'web':<{W_SOURCE}}", style="bright_blue")
            line.append(f"{method:<{W_METHOD}}", style=_METHOD_STYLE.get(method, "bold"))
            line.append_text(status_cell)
            if secs is not None:
                line.append(f"{_fmt_duration(secs):>{W_DURATION}}", style=_duration_style(secs))
            else:
                line.append(" " * W_DURATION)
            line.append("  ")
            line.append_text(_path_text(path, query, path_width))
            if show_client:
                client_name, client_ip = _clients.parts(m["client"])
                user = (m.get("user") or "")[:12]
                name_room = W_CLIENT - len(client_ip) - 1 - (len(user) + 1 if user else 0)
                if client_name and len(client_name) > name_room:
                    client_name = client_name[:name_room - 1] + "~" if name_room >= 4 else ""
                line.append("  ")
                if user:
                    line.append(user + "@", style="bold green")
                if client_name:
                    line.append(client_name + "/", style="magenta")
                line.append(client_ip, style="dim")

            row_style = _ROW_TINT.get(level)
            if row_style is None and ZEBRA and number % 2 == 0:
                row_style = _ZEBRA_STYLE
            self._print_line(line, row_style)

    @staticmethod
    def _print_web_header(title):
        full_stamp, show_host, show_source, show_client, path_width = _web_layout()
        if title:
            heading = Text("web requests", style="bold bright_blue")
            if not show_host:  # hidden on narrow terminals: keep the host and date in the title
                heading.append(f"  {HOST_TAG}", style="dim magenta")
            if not full_stamp:
                heading.append(f"  {time.strftime('%Y-%m-%d')}", style="dim")
            console.print(Rule(heading, align="left", style="dim"))
        head = Text()
        head.append(" " * _WEB_INDENT)
        head.append("#".rjust(W_NUM))
        head.append("  ")
        head.append(("DATE / TIME" if full_stamp else "TIME").ljust((STAMP_WIDTH if full_stamp else TIME_WIDTH) + 2))
        if show_host:
            head.append("HOST".ljust(_HOST_COL))
        head.append("LEVEL".ljust(W_LEVEL + 1))
        if show_source:
            head.append("SOURCE".ljust(W_SOURCE))
        head.append("METHOD".ljust(W_METHOD))
        head.append("STATUS".ljust(W_STATUS))
        head.append("TIME".rjust(W_DURATION))
        head.append("  ")
        head.append("PATH".ljust(path_width))
        if show_client:
            head.append("  CLIENT")
        RichConsoleHandler._print_line(head, _HEADER_STYLE)

    # -- batch lines -------------------------------------------------------------
    def _print_batch_line(self, record, ref, text, body, tag, tag_style, stamp):
        self._report_repeats(_state.guard.flush())
        _state.web = False
        if _state.ref != ref:
            console.print()
            console.print(Rule(Text(ref, style="bold magenta"), align="left", style="dim"))
            _state.ref = ref

        elapsed = _fmt_elapsed(_state.elapsed(ref, record.created))
        completed = "COMPLETED" in text
        errored = record.levelno >= logging.ERROR
        closing = completed or errored

        connector = "dim"
        if completed:
            failures = re.search(r"failed=(\d+)", text)
            connector = "yellow" if failures and int(failures.group(1)) else "green"
        elif errored:
            connector = "red"

        left = Text()
        left.append("  " + ("\u2514\u2500" if closing else "\u251c\u2500") + " ", style=connector)
        left.append(stamp + " ", style="dim")
        left.append(f"{elapsed:<{_ELAPSED_WIDTH - 1}}", style="dim cyan")
        left.append_text(_host_text())
        left.append(f"{tag:<5}  ", style=tag_style)
        self._print_row(left, body)

        _state.gap = True
        if closing:
            _state.ref = None
            _state.forget(ref)

    # -- general lines -------------------------------------------------------------
    def _print_general_line(self, record, text, body, tag, tag_style, stamp, collapse=True):
        if collapse:
            show, pending = _state.guard.seen((record.levelno, record.name, text))
            self._report_repeats(pending)
            if not show:
                return
        else:
            self._report_repeats(_state.guard.flush())
        _state.web = False
        if _state.gap:
            console.print()
            _state.gap = False
        _state.ref = None

        origin = _ORIGIN_NAMES.get(record.name) or record.name.split(".")[-1][:14]
        left = Text()
        left.append(" " * _INDENT + stamp + " " * _ELAPSED_WIDTH, style="dim")
        left.append_text(_host_text())
        left.append(f"{tag:<5}  ", style=tag_style)
        left.append(f"{origin:<14}  ", style=_ORIGIN_STYLE.get(origin, "bright_blue"))
        self._print_row(left, body)

    # -- shared -------------------------------------------------------------------
    @staticmethod
    def _print_row(left, body):
        row = Table.grid(padding=0, expand=True)
        row.add_column(no_wrap=True)
        row.add_column(ratio=1, overflow="fold")
        row.add_row(left, body)
        console.print(row)

    @staticmethod
    def _print_line(text, style=None):
        """One full-width line; the style (header bar, zebra stripe, tint) fills the whole row."""
        row = Table.grid(padding=0, expand=True)
        row.add_column(no_wrap=True, overflow="crop")
        row.add_row(text, style=style)
        console.print(row)

    @staticmethod
    def _report_repeats(count):
        if count:
            noun = "time" if count == 1 else "times"
            console.print(Text(" " * _MESSAGE_INDENT + f"(above message repeated {count} more {noun})",
                               style="dim"))


# ------------------------------------------------------------------ logging configuration
def _build_logging_config():
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "filters": {
            "redact": {"()": f"{__name__}.RedactFilter"},
            "context": {"()": f"{__name__}.ContextFilter"},
        },
        "formatters": {
            "plain": {
                "format": ("%(asctime)s | %(levelname)-8s | %(hostname)s | %(ip)s | pid=%(process)d | "
                           "client=%(client)s | %(batch)-21s | %(name)s | %(message)s"),
                "datefmt": "%Y-%m-%d %H:%M:%S",
            },
        },
        "handlers": {
            "console": {"()": f"{__name__}.RichConsoleHandler"},
            "file": {
                "class": "logging.handlers.RotatingFileHandler",
                "filename": str(LOG_FILE),
                "maxBytes": 10_000_000,
                "backupCount": 5,
                "encoding": "utf-8",
                "delay": True,
                "formatter": "plain",
                "filters": ["redact", "context"],
            },
            "errors": {
                "class": "logging.handlers.RotatingFileHandler",
                "filename": str(ERROR_LOG_FILE),
                "maxBytes": 5_000_000,
                "backupCount": 5,
                "encoding": "utf-8",
                "delay": True,
                "level": "WARNING",
                "formatter": "plain",
                "filters": ["redact", "context"],
            },
        },
        "root": {"handlers": ["console", "file", "errors"], "level": LOG_LEVEL},
        "loggers": {
            # SUMMARY lines go to the file only; the console already shows the card.
            "vfm.batch": {"handlers": ["file"], "level": "INFO", "propagate": False},
            # Request lines from AccessLogMiddleware: no handler of their own, they
            # reach the rich handler and the log files through root.
            "vfm.access": {"handlers": [], "level": "INFO", "propagate": True},
            # Remove django/daphne's own console handlers so requests print once,
            # through the rich handler (via root).
            # Django's own "django" logger has a bare console handler that would print every
            # request a second time, raw and without a timestamp. (This also drops Django's
            # mail_admins handler; errors still reach the console and both log files.)
            "django": {"handlers": [], "level": "INFO", "propagate": True},
            "django.server": {"handlers": [], "propagate": True},
            "django.channels.server": {"handlers": [], "propagate": True},
            "daphne": {"handlers": [], "propagate": True},

            # gunicorn: startup/worker lines go through the rich handler
            "gunicorn": {"handlers": [], "propagate": True},
            "gunicorn.error": {"handlers": [], "level": "INFO", "propagate": True},
            "gunicorn.access": {"handlers": [], "level": "WARNING", "propagate": False},
            # uvicorn.error carries "connection open/closed" and "[accepted]" noise:
            # warnings and errors only. the ws rows come from AccessLogMiddleware.
            "uvicorn": {"handlers": [], "propagate": True},
            "uvicorn.error": {"handlers": [], "level": "WARNING", "propagate": True},
            "uvicorn.access": {"handlers": [], "level": "WARNING", "propagate": False},
            "websockets": {"handlers": [], "level": "WARNING", "propagate": True},

            "paramiko": {"level": "WARNING"},
            "py.warnings": {"level": "ERROR"},
            "celery.app.trace": {"level": "WARNING"},
            "celery.worker.strategy": {"level": "WARNING"},
            "django.db.backends": {"level": "WARNING"},
            "django.utils.autoreload": {"level": "WARNING"},
            "asyncio": {"level": "WARNING"},
            "urllib3": {"level": "WARNING"},
        },
    }


LOGGING = _build_logging_config()


# ------------------------------------------------------------------ banner and summary
def _section(title, style="cyan"):
    console.print()
    console.print(Rule(Text(title, style=f"bold {style}"), align="left", style=style))


def _key_values(pairs):
    grid = Table.grid(padding=(0, 3))
    grid.add_column(style="dim")
    grid.add_column()
    for label, value in pairs:
        grid.add_row(label, str(value))
    console.print(Padding(grid, (0, 0, 0, 2)))


def print_banner(role="worker", facts=None):
    """Start-up block showing where this process logs. facts are extra (label, value) pairs."""
    style = _ROLE_STYLE.get(role, "cyan")
    pairs = [("Host", HOSTNAME), ("IP address", LOCAL_IP), ("Process", f"pid {os.getpid()}")]
    pairs.extend(facts or [])
    pairs.extend([
        ("Log level", LOG_LEVEL),
        ("Log file", LOG_FILE),
        ("Error log", ERROR_LOG_FILE),
        ("Started", time.strftime(STAMP_FMT)),
    ])
    with _state.lock:
        _state.close_group()
        _section(f"VFM Suite {role}", style)
        _key_values(pairs)
        console.print(Rule(style=style))


def print_schedule(entries, limit=30):
    """Beat schedule table. entries is a list of (name, task, schedule description)."""
    if not entries:
        return
    table = Table(box=box.SIMPLE_HEAD, show_edge=False, pad_edge=False,
                  header_style="bold dim", padding=(0, 2))
    table.add_column("SCHEDULED TASK", style="magenta", overflow="fold")
    table.add_column("TASK", style="cyan", overflow="fold")
    table.add_column("RUNS", style="yellow", overflow="fold")
    for name, task, when in entries[:limit]:
        table.add_row(name, task, when)
    with _state.lock:
        _state.close_group()
        console.print(Padding(table, (0, 0, 0, 2)))
        if len(entries) > limit:
            console.print(Text(f"  ... and {len(entries) - limit} more scheduled tasks", style="dim"))
        console.print(Rule(style="magenta"))


_summary_done = False


def print_session_summary(role="worker"):
    """Totals for this process, printed once when the worker or beat shuts down."""
    global _summary_done
    if _summary_done:
        return
    _summary_done = True

    data = stats()
    hours, rest = divmod(data["uptime_s"], 3600)
    minutes, seconds = divmod(rest, 60)
    style = _ROLE_STYLE.get(role, "cyan")
    pairs = [
        ("Host", HOSTNAME),
        ("IP address", LOCAL_IP),
        ("Ended", time.strftime(STAMP_FMT)),
        ("Uptime", f"{hours:d}h {minutes:02d}m {seconds:02d}s"),
        ("Batches submitted", data["submitted"]),
        ("Batches completed", data["completed"]),
        ("Submission failures", data["failed_submissions"]),
        ("Rows succeeded", f"{data['rows_ok']:,}"),
        ("Rows failed", f"{data['rows_failed']:,}"),
        ("Tasks run", data["tasks_run"]),
        ("Tasks failed", data["tasks_failed"]),
        ("Tasks retried", data["tasks_retried"]),
    ]
    if role == "beat" or data["beat_sent"]:
        pairs.append(("Beat dispatches", data["beat_sent"]))
    with _state.lock:
        _state.close_group()
        _section(f"Session summary ({role})", style)
        _key_values(pairs)
        console.print(Rule(style=style))


# ------------------------------------------------------------------ celery integration
def _task_label(task):
    """Short task name: 'vfmBatchProcessing.tasks.poll_results' -> 'poll_results'."""
    return str(getattr(task, "name", None) or "task").rsplit(".", 1)[-1]


def _describe_schedule(sched):
    """Readable text for a Celery schedule (interval or crontab)."""
    if sched is None:
        return "-"
    human = getattr(sched, "human_seconds", None)
    if isinstance(human, str):
        return f"every {human}"
    return re.sub(r"^<|>$", "", repr(sched))


def _worker_facts(consumer):
    """(label, value) pairs describing a running Celery worker. Anything unavailable is skipped."""
    facts = []
    app = getattr(consumer, "app", None)

    def add(label, getter):
        try:
            value = getter()
        except Exception:
            return
        if value not in (None, "", []):
            facts.append((label, value))

    def pool_text():
        name = type(consumer.pool).__module__.rsplit(".", 1)[-1]
        size = getattr(consumer.pool, "limit", None) or getattr(consumer.pool, "num_processes", None)
        return f"{name} (concurrency {size})" if size else name

    def tasks_text():
        names = sorted(n.rsplit(".", 1)[-1] for n in app.tasks if not n.startswith("celery."))
        shown = ", ".join(names[:6]) + (", ..." if len(names) > 6 else "")
        return f"{len(names)} registered: {shown}" if names else None

    add("Node", lambda: consumer.hostname)
    add("App", lambda: app.main)
    add("Broker", lambda: _redact_url(app.conf.broker_url))
    add("Pool", pool_text)
    add("Queues", lambda: ", ".join(sorted(q.name for q in consumer.task_consumer.queues)))
    add("Tasks", tasks_text)
    return facts


def _beat_facts(service):
    """(label, value) pairs describing a running Celery beat service."""
    facts = []

    def add(label, getter):
        try:
            value = getter()
        except Exception:
            return
        if value not in (None, "", []):
            facts.append((label, value))

    add("Scheduler", lambda: type(service.scheduler).__name__)
    add("Broker", lambda: _redact_url(service.app.conf.broker_url))
    add("Max interval", lambda: f"{int(service.max_interval)}s")
    return facts


def _beat_entries(service):
    """(name, task, schedule text) for every entry in the beat schedule."""
    try:
        schedule = service.scheduler.schedule
        items = sorted(schedule.items())
    except Exception:
        return []
    return [
        (str(name), str(getattr(entry, "task", "") or "").rsplit(".", 1)[-1],
         _describe_schedule(getattr(entry, "schedule", None)))
        for name, entry in items
    ]


# Make the Celery worker and beat use this configuration instead of their own log format.
try:
    from celery.signals import (
        beat_init, setup_logging, task_failure, task_postrun, task_prerun,
        task_retry, worker_ready, worker_shutdown,
    )

    _worker_log = logging.getLogger("vfm.worker")
    _task_started = {}

    @setup_logging.connect
    def _celery_use_django_logging(*args, **kwargs):
        logging.config.dictConfig(LOGGING)

    @worker_ready.connect
    def _celery_banner(sender=None, **kwargs):
        print_banner("worker", _worker_facts(sender))

    @worker_shutdown.connect
    def _celery_summary(*args, **kwargs):
        print_session_summary("worker")

    @beat_init.connect
    def _celery_beat_banner(sender=None, **kwargs):
        print_banner("beat", _beat_facts(sender))
        print_schedule(_beat_entries(sender))
        atexit.register(print_session_summary, "beat")  # beat has no shutdown signal

    @task_prerun.connect
    def _celery_task_started(task_id=None, **kwargs):
        if len(_task_started) > 1000:
            _task_started.pop(next(iter(_task_started)), None)
        _task_started[task_id] = time.monotonic()

    @task_postrun.connect
    def _celery_task_finished(task_id=None, task=None, state=None, **kwargs):
        started = _task_started.pop(task_id, None)
        elapsed = None if started is None else time.monotonic() - started
        _stats.bump("tasks_run")
        if elapsed is not None and elapsed >= SLOW_TASK_SECONDS:
            _worker_log.warning("Task %s slow: %s state=%s", _task_label(task), _fmt_duration(elapsed), state)
        elif LOG_TASKS:
            took = "" if elapsed is None else f" in {_fmt_duration(elapsed)}"
            _worker_log.info("Task %s finished%s state=%s", _task_label(task), took, state)

    @task_failure.connect
    def _celery_task_failed(*args, **kwargs):
        _stats.bump("tasks_failed")  # the traceback itself is logged by celery.app.trace

    @task_retry.connect
    def _celery_task_retry(sender=None, request=None, reason=None, **kwargs):
        _stats.bump("tasks_retried")
        attempt = (getattr(request, "retries", 0) or 0) + 1
        _worker_log.warning("Task %s retry #%d scheduled: %s", _task_label(sender), attempt,
                            str(reason)[:200])
except ImportError:
    pass


# ------------------------------------------------------------------ batch card
def print_batch_card(batch_ref, csv_name, rows, status, size_bytes=None,
                     submitted_at=None, duration_s=None, ok=None, failed=None, note=None):
    """Bordered summary panel for a batch."""
    state = status.upper()
    tone = {"COMPLETED": "yellow" if failed else "green", "APPROVED": "green",
            "PROCESSING": "yellow", "PENDING": "yellow", "FAILED": "red"}.get(state, "white")

    grid = Table.grid(padding=(0, 3))
    grid.add_column(style="dim")
    grid.add_column()
    grid.add_row("File", Text(csv_name, style="cyan"))
    grid.add_row("Rows", Text(f"{rows:,}", style="bright_cyan"))
    if size_bytes is not None:
        grid.add_row("Size", Text(f"{size_bytes:,} bytes", style="bright_cyan"))
    grid.add_row("Status", Text(state, style=f"bold {tone}"))
    if submitted_at:
        grid.add_row("Submitted", str(submitted_at))
    if duration_s is not None:
        grid.add_row("Duration", f"{duration_s:.1f}s")
    if ok is not None:
        grid.add_row("Succeeded", Text(f"{ok:,}", style="green"))
    if failed is not None:
        grid.add_row("Failed", Text(f"{failed:,}", style="bold red" if failed else "green"))
    if ok is not None and (ok + (failed or 0)) > 0:
        grid.add_row("Success rate", f"{ok / (ok + (failed or 0)) * 100:.1f}%")
    grid.add_row("Host", f"{HOSTNAME} ({LOCAL_IP})")
    if note:
        grid.add_row("Note", Text(note, style="yellow"))

    subtitle = Text(f"{time.strftime(STAMP_FMT)}  {HOST_TAG}", style="dim")
    width = max(console.measure(grid).maximum + 6, len(subtitle.plain) + 6, len(batch_ref) + 8)
    panel = Panel(
        grid,
        title=Text(batch_ref, style="bold magenta"),
        subtitle=subtitle,
        box=box.SQUARE,
        border_style=tone,
        expand=True,
        width=width,
        padding=(0, 2),
    )
    with _state.lock:
        _state.close_group()
        console.print(Padding(panel, (0, 0, 0, 2), expand=False))

    logging.getLogger("vfm.batch").info(
        "SUMMARY | batch=%s | file=%s | rows=%s | status=%s | ok=%s | failed=%s | duration=%s",
        batch_ref, csv_name, rows, status, ok, failed,
        None if duration_s is None else round(duration_s, 1))


# ------------------------------------------------------------------ batch events
_t24 = logging.getLogger("vfmBatchProcessing.t24_integration")
_tasks = logging.getLogger("vfmBatchProcessing.tasks")


def processing(ref):
    """Batch moved to PROCESSING. Returns a start time to pass to uploaded()/completed()."""
    _t24.info("Batch %s: moved to PROCESSING for T24 submission", ref)
    _stats.bump("submitted")
    return time.monotonic()


def built(ref, rows):
    _t24.info("Batch %s: built headerless CSV rows=%d", ref, rows)


def uploaded(ref, csv_name, rows, size_bytes, started=None):
    """CSV uploaded to T24. Prints the PROCESSING card."""
    _t24.info("Batch %s: uploaded %s size=%d bytes", ref, csv_name, size_bytes)
    elapsed = (time.monotonic() - started) if started else None
    print_batch_card(ref, csv_name, rows=rows, status="PROCESSING",
                     size_bytes=size_bytes, duration_s=elapsed)


def result_pending(ref, csv_name, attempt=1):
    """Result file not there yet. WARN on attempt 1 and every 10th, otherwise DEBUG."""
    if attempt == 1 or attempt % 10 == 0:
        _tasks.warning("Batch %s: result file not available yet for %s attempt=%d",
                       ref, csv_name, attempt)
    else:
        _tasks.debug("Batch %s: result file not available yet attempt=%d", ref, attempt)


def result_found(ref, result_name):
    _t24.info("Batch %s: result file found %s", ref, result_name)


def row_failed(ref, row_number, code):
    _tasks.warning("Batch %s row %d FAILED code=%s", ref, row_number, code)


def completed(ref, csv_name, rows, ok, failed, started=None):
    """Results parsed. Prints the COMPLETED card."""
    _tasks.info("Batch %s: COMPLETED ok=%d failed=%d", ref, ok, failed)
    _stats.bump("completed")
    _stats.bump("rows_ok", ok)
    _stats.bump("rows_failed", failed)
    elapsed = (time.monotonic() - started) if started else None
    print_batch_card(ref, csv_name, rows=rows, status="COMPLETED",
                     ok=ok, failed=failed, duration_s=elapsed)


def failed(ref, reason, rows=None, attempt=None, max_attempts=None,
           retry_in=None, exc_info=False):
    """Submission failed. Prints the FAILED card."""
    if retry_in is not None:
        _tasks.warning("Batch %s: submission retry in %ds attempt=%s/%s",
                       ref, retry_in, attempt, max_attempts)
    _t24.error("Batch %s: %s", ref, reason, exc_info=exc_info)
    _stats.bump("failed_submissions")
    note = f"Retry scheduled in {retry_in}s" if retry_in is not None else reason
    print_batch_card(ref, "-", rows=rows or 0, status="FAILED", note=note[:300])


# ------------------------------------------------------------------ asgi access log
_access = logging.getLogger("vfm.access")


def _asgi_client(scope):
    client = scope.get("client")
    if not client:
        return "-:0"
    host, port = client[0], client[1]
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


class AccessLogMiddleware:
    """ASGI middleware that logs the same lines Daphne printed locally,
    so the ledger gets durations and ws rows under gunicorn/uvicorn too."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        kind = scope["type"]
        if kind not in ("http", "websocket"):
            return await self.app(scope, receive, send)

        qs = scope.get("query_string", b"").decode("latin-1")
        target = scope.get("path", "/") + (f"?{qs}" if qs else "")
        who = _asgi_client(scope)

        if kind == "http":
            started = time.perf_counter()
            status = 500

            async def send_http(message):
                nonlocal status
                if message["type"] == "http.response.start":
                    status = message["status"]
                await send(message)

            try:
                await self.app(scope, receive, send_http)
            except asyncio.CancelledError:
                status = 499 if status == 500 else status
                raise
            finally:
                _access.info("HTTP %s %s %d [%.3f, %s]", scope["method"], target,
                             status, time.perf_counter() - started, who)
            return

        accepted = False

        async def send_ws(message):
            nonlocal accepted
            if message["type"] == "websocket.accept":
                accepted = True
                _access.info("WebSocket CONNECT %s [%s]", target, who)
            elif message["type"] == "websocket.close" and not accepted:
                _access.info("WebSocket REJECT %s [%s]", target, who)
            await send(message)

        try:
            await self.app(scope, receive, send_ws)
        finally:
            if accepted:
                _access.info("WebSocket DISCONNECT %s [%s]", target, who)


# ------------------------------------------------------------------ gunicorn settings
# gunicorn reads these module-level names when started with:  -c python:vfmSuite.logging_utils
# (this replaces a separate gunicorn.conf.py; unknown names in this module are ignored)
logconfig_dict = LOGGING        # master and workers log through the rich handler
forwarded_allow_ips = "*"       # only nginx can reach port 8000, so trust X-Forwarded-For
accesslog = None                # access lines come from AccessLogMiddleware