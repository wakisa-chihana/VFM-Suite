import ipaddress
import logging
import os
import re
import signal
import time
from collections import defaultdict, deque
from datetime import datetime
from pathlib import Path


BLOCKLIST_PATH = Path("/etc/nginx/managed/blocked-ips.map")
PROBE_LOG_PATH = Path("/var/log/nginx/probe-requests.log")
PROBE_LIMIT = 10
PROBE_WINDOW_SECONDS = 60
POLL_INTERVAL_SECONDS = 1
PROBE_LOG_PATTERN = re.compile(r'^(\S+)\s+(\S+)\s+"([^"]+)"\s+(\d{3})$')

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)
logger = logging.getLogger("nginx-blocklist")


def _parse_map_entries():
    entries = set()
    for line_number, line in enumerate(
        BLOCKLIST_PATH.read_text(encoding="utf-8").splitlines(),
        start=1,
    ):
        entry = line.partition("#")[0].strip()
        if not entry:
            continue
        parts = entry.split()
        if len(parts) != 2 or parts[1] != "1;":
            raise ValueError(
                f"{BLOCKLIST_PATH}:{line_number}: expected 'IP 1;'"
            )
        try:
            network = ipaddress.ip_network(parts[0], strict=False)
        except ValueError as exc:
            raise ValueError(
                f"{BLOCKLIST_PATH}:{line_number}: invalid IP or CIDR"
            ) from exc
        if "/" in parts[0]:
            entries.add(str(network))
        else:
            entries.add(str(network.network_address))
    return entries


def _parse_probe(line):
    match = PROBE_LOG_PATTERN.match(line.strip())
    if not match:
        return None
    ip_address, timestamp, path, _status = match.groups()
    try:
        normalized_ip = str(ipaddress.ip_address(ip_address))
        event_time = datetime.fromisoformat(timestamp).timestamp()
    except ValueError:
        return None
    return normalized_ip, event_time, path


def _append_blocked_ip(ip_address):
    entries = _parse_map_entries()
    client_ip = ipaddress.ip_address(ip_address)
    for entry in entries:
        network = ipaddress.ip_network(entry, strict=False)
        if client_ip.version == network.version and client_ip in network:
            return False
    with BLOCKLIST_PATH.open("a", encoding="utf-8") as blocklist:
        blocklist.write(f"{ip_address} 1; # automatic scanner block\n")
        blocklist.flush()
        os.fsync(blocklist.fileno())
    return True


def _reload_nginx():
    try:
        os.kill(1, signal.SIGHUP)
    except OSError:
        logger.exception("Could not reload Nginx after blocklist update")
        return False
    return True


def _follow_probe_log(offset, probe_times, blocked_entries):
    try:
        size = PROBE_LOG_PATH.stat().st_size
    except FileNotFoundError:
        return offset, blocked_entries
    if size < offset:
        offset = 0

    with PROBE_LOG_PATH.open("r", encoding="utf-8", errors="replace") as probe_log:
        probe_log.seek(offset)
        for line in probe_log:
            parsed = _parse_probe(line)
            if not parsed:
                continue
            ip_address, event_time, path = parsed
            if ip_address in blocked_entries:
                continue

            recent = probe_times[ip_address]
            cutoff = event_time - PROBE_WINDOW_SECONDS
            while recent and recent[0] < cutoff:
                recent.popleft()
            recent.append(event_time)

            if len(recent) < PROBE_LIMIT:
                continue
            if not _append_blocked_ip(ip_address):
                continue

            logger.warning(
                "Added %s to the Nginx blocklist after %s probes in %ss (latest path: %s)",
                ip_address,
                PROBE_LIMIT,
                PROBE_WINDOW_SECONDS,
                path,
            )
        offset = probe_log.tell()
    return offset, blocked_entries


def main():
    blocked_entries = _parse_map_entries()
    probe_times = defaultdict(deque)
    try:
        offset = PROBE_LOG_PATH.stat().st_size
    except FileNotFoundError:
        offset = 0
    last_map_mtime = BLOCKLIST_PATH.stat().st_mtime_ns

    logger.info(
        "Watching %s and %s (currently %s entries)",
        PROBE_LOG_PATH,
        BLOCKLIST_PATH,
        len(blocked_entries),
    )
    while True:
        offset, blocked_entries = _follow_probe_log(
            offset,
            probe_times,
            blocked_entries,
        )
        current_mtime = BLOCKLIST_PATH.stat().st_mtime_ns
        if current_mtime != last_map_mtime:
            try:
                updated_entries = _parse_map_entries()
            except ValueError:
                logger.exception("Invalid Nginx blocklist; keeping current rules")
                last_map_mtime = current_mtime
            else:
                removed_entries = blocked_entries - updated_entries
                for entry in removed_entries:
                    probe_times.pop(entry, None)
                if _reload_nginx():
                    added_entries = updated_entries - blocked_entries
                    blocked_entries = updated_entries
                    last_map_mtime = current_mtime
                    for entry in added_entries:
                        probe_times.pop(entry, None)
                    logger.info(
                        "Reloaded Nginx blocklist (%s entries)",
                        len(blocked_entries),
                    )
        time.sleep(POLL_INTERVAL_SECONDS)


if __name__ == "__main__":
    main()
