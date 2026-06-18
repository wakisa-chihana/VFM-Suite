def batch_header_notifications(request):
    """Expose recent batch-processing notifications to shared headers."""
    user = getattr(request, 'user', None)
    if not user or not user.is_authenticated:
        return {
            'batch_header_notifications': [],
            'batch_header_unread_notifications': 0,
        }

    try:
        from .models import BatchNotification
        notifications = list(
            BatchNotification.objects.filter(user=user)
            .select_related('batch')
            .order_by('-created_at')[:8]
        )
        unread_count = BatchNotification.objects.filter(user=user, is_read=False).count()
    except Exception:
        notifications = []
        unread_count = 0

    return {
        'batch_header_notifications': notifications,
        'batch_header_unread_notifications': unread_count,
    }
