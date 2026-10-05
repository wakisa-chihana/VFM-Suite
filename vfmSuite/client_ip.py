import ipaddress


def get_client_ip(request):
    """Return the client address supplied by the configured reverse proxy."""
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    candidate = forwarded.split(",", 1)[0].strip() if forwarded else ""
    for value in (candidate, request.META.get("REMOTE_ADDR", "").strip()):
        if not value:
            continue
        try:
            return str(ipaddress.ip_address(value))
        except ValueError:
            continue
    return "unknown"
