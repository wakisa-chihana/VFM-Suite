import logging
import os
import socket

logger = logging.getLogger(__name__)


def scan_file(uploaded_file) -> bool:
    """Scan an uploaded file with ClamAV when configured.

    If CLAMAV_ENABLED is false (default), this is a no-op that returns True.
    When enabled, failures are treated as unsafe unless CLAMAV_FAIL_OPEN=True.
    """
    enabled = os.environ.get('CLAMAV_ENABLED', 'False').lower() in {'1', 'true', 'yes', 'on'}
    if not enabled:
        return True

    fail_open = os.environ.get('CLAMAV_FAIL_OPEN', 'False').lower() in {'1', 'true', 'yes', 'on'}
    host = os.environ.get('CLAMAV_HOST', '127.0.0.1')
    port = int(os.environ.get('CLAMAV_PORT', '3310'))
    timeout = float(os.environ.get('CLAMAV_TIMEOUT', '5'))

    position = None
    try:
        if hasattr(uploaded_file, 'tell') and hasattr(uploaded_file, 'seek'):
            position = uploaded_file.tell()
            uploaded_file.seek(0)

        with socket.create_connection((host, port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            sock.sendall(b'zINSTREAM\0')
            for chunk in uploaded_file.chunks() if hasattr(uploaded_file, 'chunks') else iter(lambda: uploaded_file.read(8192), b''):
                if not chunk:
                    continue
                sock.sendall(len(chunk).to_bytes(4, 'big') + chunk)
            sock.sendall((0).to_bytes(4, 'big'))
            response = sock.recv(4096).decode('utf-8', errors='replace')

        clean = 'OK' in response and 'FOUND' not in response
        if not clean:
            logger.warning('ClamAV rejected upload: %s', response.strip())
        return clean
    except Exception as exc:
        logger.exception('ClamAV scan failed to %s:%s: %s', host, port, exc)
        return bool(fail_open)
    finally:
        if position is not None:
            try:
                uploaded_file.seek(position)
            except Exception:
                pass
