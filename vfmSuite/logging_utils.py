"""VFM Suite logging.

Console output is a professional, batch-grouped log with no emoji or pictographs:

    ----- BATCH-20260929-485102 ------------------------------------------
      |- 10:23:12 +0.0s    INFO   moved to PROCESSING for T24 submission
      |- 10:23:19 +7.1s    WARN   result file not available yet ... attempt=1
      '- 10:24:52 +100.4s  INFO   COMPLETED ok=119 failed=0

         10:24:41          ERROR  tasks   cannot connect to T24 server
                                          Caused by TimeoutError
                                          at t24_integration.py:311 in _get_ssh_client

Web requests are printed as aligned columns:

         10:43:14          INFO   web     GET   200      1.74s  /vfmBatchProcessing/authoriser/...  127.0.0.1
         10:42:43          WARN   ws      WS    reject          /ws/vfmBatchProcessing/...          127.0.0.1

(The real output uses box-drawing lines instead of the ASCII shown above.)

What this module provides
-------------------------
* Console handler: batch tree, elapsed time per batch, aligned columns,
  long lines shortened, Celery task ids removed, repeated messages collapsed.
* Web request lines (HTTP and WebSocket) parsed into method, status, duration,
  path and client columns, with status and duration coloring. Static files and
  WebSocket handshakes are hidden on the console (the log file keeps them).
* File logging: full untruncated messages and tracebacks in logs/vfm.log,
  plus a WARNING-and-above file, logs/vfm.error.log.
* Redaction of passwords, tokens and secrets in every output.
* Batch cards (bordered summary panels) for PROCESSING, COMPLETED and FAILED.
* Worker start-up banner and a session summary when the worker stops.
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
VFM_LOG_DIR          directory for log files, default <project>/logs
VFM_LOG_COLOR        set to 0 to disable colors (NO_COLOR is also honored)
VFM_LOG_REDACT       set to 0 to disable secret masking, default on
VFM_LOG_QUIET_PATHS  comma-separated path prefixes hidden from the console
                     unless the response is 4xx/5xx,
                     default /static/,/media/,/favicon.ico
VFM_LOG_PATH_WIDTH   maximum characters of a request path on the console, default 64
"""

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
USE_COLOR = _env_flag("VFM_LOG_COLOR", True) and "NO_COLOR" not in os.environ
REDACT_SECRETS = _env_flag("VFM_LOG_REDACT", True)

QUIET_PATHS = tuple(
    p.strip()
    for p in (os.environ.get("VFM_LOG_QUIET_PATHS") or "/static/,/media/,/favicon.ico").split(",")
    if p.strip()
)
PATH_WIDTH = _env_int("VFM_LOG_PATH_WIDTH", 64, minimum=30)
SHOW_HANDSHAKE = logging.getLevelName(LOG_LEVEL) <= logging.DEBUG

LOG_DIR = Path(os.environ.get("VFM_LOG_DIR") or Path(__file__).resolve().parent.parent / "logs")
LOG_DIR.mkdir(parents=True, exist_ok=True)
LOG_FILE = LOG_DIR / "vfm.log"
ERROR_LOG_FILE = LOG_DIR / "vfm.error.log"

for _stream in (sys.stdout, sys.stderr):  # Windows: allow box-drawing characters
    try:
        _stream.reconfigure(encoding="utf-8")
    except Exception:
        pass

console = Console(highlight=False, no_color=not USE_COLOR)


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

# Applied in order; later patterns win where they overlap.
HIGHLIGHTS = [
    (re.compile(r"\b\d[\d,.:]*\b"), "bright_cyan"),
    (re.compile(r"\b\w+(?==)"), "blue"),
    (re.compile(r"\b[\w\-]+\.(?:csv|txt)\b", re.I), "cyan"),
    (re.compile(r"\b(?:APPROVED|COMPLETED|SUCCESS(?:FUL)?|submitted|uploaded|reachable|sent)\b", re.I),
     "bold green"),
    (re.compile(r"\b(?:PROCESSING|PENDING|retry|not available yet|waiting)\b", re.I), "bold yellow"),
    (re.compile(r"\b(?:FAILED|ERROR|timeout|unreachable|DoesNotExist|expired)\b", re.I), "bold red"),
    (re.compile(r"\bFT\d+\w*"), "green"),
    (re.compile(r"BATCH-\d{8}-\d+"), "bold magenta"),
]

_BATCH_RE = re.compile(r"BATCH-\d{8}-\d+")
# "Task vfmBatchProcessing.tasks.foo[0ab6889c-...]" -> "Task foo"
_TASK_ID_RE = re.compile(r"Task (?:[\w.]+\.)?(\w+)\[[0-9a-fA-F-]{36}\]")
_SECRET_RE = re.compile(
    r"(?i)\b([\w.-]*(?:password|passwd|pwd|secret|token|api[_-]?key|authorization))"
    r"(\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|\S+)"
)

# "HTTP GET /path?x=1 200 [0.13, 127.0.0.1:50392]"  /  "WebSocket REJECT /ws/x/ [127.0.0.1:50399]"
_WEB_RE = re.compile(
    r"^(?P<proto>HTTP|WebSocket) (?P<verb>[A-Z]+) (?P<path>\S+)"
    r"(?: (?P<status>\d{3}))?"
    r" \[(?:(?P<secs>[\d.]+), )?(?P<client>[^\]]+)\]$"
)
_UUID_RE = re.compile(
    r"\b([0-9a-fA-F]{8})-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_WS_STYLE = {"CONNECT": "green", "REJECT": "yellow", "DISCONNECT": "dim", "HANDSHAKING": "dim"}


# ------------------------------------------------------------------ text helpers
def redact(text):
    """Mask values that follow password/secret/token style keys."""
    return _SECRET_RE.sub(r"\1\2********", text)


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


# ------------------------------------------------------------------ filters
class RedactFilter(logging.Filter):
    """Masks secrets in file output (the console handler redacts on its own)."""

    def filter(self, record):
        if REDACT_SECRETS:
            try:
                record.msg = redact(record.getMessage())
                record.args = ()
            except Exception:
                pass
        return True


class ContextFilter(logging.Filter):
    """Adds %(batch)s (the BATCH-... reference in the message, or '-') for the file format."""

    def filter(self, record):
        try:
            match = _BATCH_RE.search(record.getMessage())
        except Exception:
            match = None
        record.batch = match.group(0) if match else "-"
        return True


# ------------------------------------------------------------------ session statistics
class _Stats:
    """Counters for the current process, reported when the worker stops."""

    def __init__(self):
        self._lock = threading.Lock()
        self.started_at = time.time()
        self._counts = {"submitted": 0, "completed": 0, "failed_submissions": 0,
                        "rows_ok": 0, "rows_failed": 0}

    def bump(self, name, amount=1):
        with self._lock:
            self._counts[name] = self._counts.get(name, 0) + amount

    def snapshot(self):
        with self._lock:
            data = dict(self._counts)
        data["uptime_s"] = int(time.time() - self.started_at)
        return data


_stats = _Stats()


def stats():
    """Counters for this process: submitted, completed, failed_submissions, rows_ok, rows_failed, uptime_s."""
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


class _ConsoleState:
    """Which batch group is open, when each batch was first seen, and repeat tracking."""

    def __init__(self):
        self.lock = threading.RLock()
        self.ref = None
        self.gap = False
        self.first_seen = {}
        self.guard = _RepeatGuard()

    def close_group(self):
        self.ref = None
        self.gap = False

    def elapsed(self, ref, created):
        start = self.first_seen.setdefault(ref, created)
        if len(self.first_seen) > 200:
            self.first_seen.pop(next(iter(self.first_seen)))
        return max(0.0, created - start)

    def forget(self, ref):
        self.first_seen.pop(ref, None)


_state = _ConsoleState()

# Column layout shared by batch lines and general lines so timestamps line up.
_INDENT = 5          # width of "  |- " before the timestamp
_ELAPSED_WIDTH = 9   # timestamp column is followed by this much room for "+12.3s"
_MESSAGE_INDENT = _INDENT + 8 + 1 + _ELAPSED_WIDTH - 1 + 7


class RichConsoleHandler(logging.Handler):
    """Batch-grouped console output. Full detail goes to the log files."""

    def emit(self, record):
        try:
            self._render(record)
        except Exception:
            self.handleError(record)

    def _render(self, record):
        text = record.getMessage()
        if record.name == "celery.app.trace":
            text = _TASK_ID_RE.sub(r"Task \1", text)
        if REDACT_SECRETS:
            text = redact(text)
        text = _UUID_RE.sub(r"\1...", text)  # console only: user=d984e7cc... instead of the full uuid

        web = _WEB_RE.match(text)
        if web:
            self._render_web(record, web)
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

        stamp = time.strftime("%H:%M:%S", time.localtime(record.created))
        with _state.lock:
            if ref:
                self._print_batch_line(record, ref, text, body, tag, tag_style, stamp)
            else:
                self._print_general_line(record, text, body, tag, tag_style, stamp)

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
            label, label_style = str(code), _status_style(code)
        else:
            level = "WARNING" if verb == "REJECT" else "INFO"
            label, label_style = verb.lower(), _WS_STYLE.get(verb, "dim")
        tag, tag_style = _LEVELS[level]

        body = Text()
        body.append(f"{'WS' if is_ws else verb:<6}", style="bold")
        body.append(f"{label:<11}", style=label_style)
        if secs is not None:
            body.append(f"{_fmt_duration(secs):>7}  ", style=_duration_style(secs))
        else:
            body.append(" " * 9)
        body.append(path if len(path) <= PATH_WIDTH else path[:PATH_WIDTH - 3] + "...")
        if query:
            body.append("?" + (query if len(query) <= 24 else query[:21] + "..."), style="dim")
        body.append("  " + m["client"].split(":")[0], style="dim")

        stamp = time.strftime("%H:%M:%S", time.localtime(record.created))
        with _state.lock:
            self._report_repeats(_state.guard.flush())
            if _state.gap:
                console.print()
                _state.gap = False
            _state.ref = None
            left = Text()
            left.append(" " * _INDENT + stamp + " " * _ELAPSED_WIDTH, style="dim")
            left.append(f"{tag:<5}  ", style=tag_style)
            left.append(f"{'ws' if is_ws else 'web':<14}  ", style="bright_blue")
            self._print_row(left, body)

    # -- batch lines -------------------------------------------------------------
    def _print_batch_line(self, record, ref, text, body, tag, tag_style, stamp):
        self._report_repeats(_state.guard.flush())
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
        left.append(f"{tag:<5}  ", style=tag_style)
        self._print_row(left, body)

        _state.gap = True
        if closing:
            _state.ref = None
            _state.forget(ref)

    # -- general lines -------------------------------------------------------------
    def _print_general_line(self, record, text, body, tag, tag_style, stamp):
        show, pending = _state.guard.seen((record.levelno, record.name, text))
        self._report_repeats(pending)
        if not show:
            return
        if _state.gap:
            console.print()
            _state.gap = False
        _state.ref = None

        origin = record.name.split(".")[-1][:14]
        left = Text()
        left.append(" " * _INDENT + stamp + " " * _ELAPSED_WIDTH, style="dim")
        left.append(f"{tag:<5}  ", style=tag_style)
        left.append(f"{origin:<14}  ", style="bright_blue")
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
                "format": "%(asctime)s | %(levelname)-8s | %(batch)-21s | %(name)s | %(message)s",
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
            # Remove django/daphne's own console handlers so requests print once,
            # through the rich handler (via root).
            "django.server": {"handlers": [], "propagate": True},
            "django.channels.server": {"handlers": [], "propagate": True},
            "daphne": {"handlers": [], "propagate": True},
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
def _section(title):
    console.print()
    console.print(Rule(Text(title, style="bold cyan"), align="left", style="cyan"))


def _key_values(pairs):
    grid = Table.grid(padding=(0, 3))
    grid.add_column(style="dim")
    grid.add_column()
    for label, value in pairs:
        grid.add_row(label, str(value))
    console.print(Padding(grid, (0, 0, 0, 2)))


def print_banner(role="worker"):
    """Start-up block showing where this process logs."""
    with _state.lock:
        _state.close_group()
        _section(f"VFM Suite {role}")
        _key_values([
            ("Host", socket.gethostname()),
            ("Process", f"pid {os.getpid()}"),
            ("Log level", LOG_LEVEL),
            ("Log file", LOG_FILE),
            ("Error log", ERROR_LOG_FILE),
            ("Started", time.strftime("%Y-%m-%d %H:%M:%S")),
        ])
        console.print(Rule(style="cyan"))


def print_session_summary():
    """Totals for this process, printed when the worker shuts down."""
    data = stats()
    hours, rest = divmod(data["uptime_s"], 3600)
    minutes, seconds = divmod(rest, 60)
    with _state.lock:
        _state.close_group()
        _section("Session summary")
        _key_values([
            ("Uptime", f"{hours:d}h {minutes:02d}m {seconds:02d}s"),
            ("Batches submitted", data["submitted"]),
            ("Batches completed", data["completed"]),
            ("Submission failures", data["failed_submissions"]),
            ("Rows succeeded", f"{data['rows_ok']:,}"),
            ("Rows failed", f"{data['rows_failed']:,}"),
        ])
        console.print(Rule(style="cyan"))


# ------------------------------------------------------------------ celery integration
# Make the Celery worker use this configuration instead of its own log format.
try:
    from celery.signals import setup_logging, worker_ready, worker_shutdown

    @setup_logging.connect
    def _celery_use_django_logging(*args, **kwargs):
        logging.config.dictConfig(LOGGING)

    @worker_ready.connect
    def _celery_banner(*args, **kwargs):
        print_banner("worker")

    @worker_shutdown.connect
    def _celery_summary(*args, **kwargs):
        print_session_summary()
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
    if note:
        grid.add_row("Note", Text(note, style="yellow"))

    panel = Panel(
        grid,
        title=Text(batch_ref, style="bold magenta"),
        subtitle=Text(time.strftime("%H:%M:%S"), style="dim"),
        box=box.SQUARE,
        border_style=tone,
        expand=False,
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