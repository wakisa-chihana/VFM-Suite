from .views import resolve_batch_layout


def batch_layout(request):
    """Expose resolved Batch Processing layout state to templates."""
    if request.path.startswith('/vfmBatchProcessing/'):
        return resolve_batch_layout(request)
    return {}
