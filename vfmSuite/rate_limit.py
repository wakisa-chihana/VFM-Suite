import time
from functools import wraps

from django.core.cache import cache
from django.http import JsonResponse


_RATE_UNITS = {
    's': 1,
    'm': 60,
    'h': 3600,
    'd': 86400,
}


def _parse_rate(rate):
    try:
        count, period = str(rate).split('/', 1)
        count = int(count)
        window = _RATE_UNITS[period.strip().lower()[0]]
    except Exception as exc:
        raise ValueError(f'Invalid rate limit {rate!r}; expected e.g. "10/m" or "100/h"') from exc
    if count <= 0:
        raise ValueError('Rate limit count must be positive')
    return count, window


def _client_ip(request):
    forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '')
    if forwarded:
        return forwarded.split(',', 1)[0].strip()
    return request.META.get('REMOTE_ADDR', '') or 'unknown'


def _identity(request, key):
    if key == 'user':
        if getattr(request, 'user', None) and request.user.is_authenticated:
            return f'user:{request.user.pk}'
        return f'ip:{_client_ip(request)}'
    if key == 'ip':
        return f'ip:{_client_ip(request)}'
    raise ValueError(f'Unsupported rate limit key {key!r}')


def rate_limit(*, key='user', rate='60/m', methods=('POST',), namespace='default'):
    """Small cache-backed fixed-window rate limiter for high-risk Django views."""
    limit, window = _parse_rate(rate)
    methods = {method.upper() for method in methods}

    def decorator(view_func):
        @wraps(view_func)
        def wrapper(request, *args, **kwargs):
            if methods and request.method.upper() not in methods:
                return view_func(request, *args, **kwargs)

            bucket = int(time.time() // window)
            cache_key = f'rl:{namespace}:{_identity(request, key)}:{bucket}'
            added = cache.add(cache_key, 1, timeout=window + 5)
            hits = 1 if added else cache.incr(cache_key)
            if hits > limit:
                response = JsonResponse({
                    'success': False,
                    'error': 'Too many requests. Please wait before trying again.',
                    'status': 'RESOURCE_EXHAUSTED',
                }, status=429)
                response['Retry-After'] = str(window - (int(time.time()) % window))
                return response
            return view_func(request, *args, **kwargs)
        return wrapper
    return decorator
