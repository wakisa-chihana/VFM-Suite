@require_POST
@rate_limit(key='ip', rate='10/m', methods=('POST',), namespace='mfa_resend')
def mfa_resend(request):
    """Resend MFA code with progressive timer delays."""
    user_pk = request.session.get('mfa_user_pk')
    if not user_pk:
        return JsonResponse({'success': False, 'error': 'Session expired.'}, status=401)

    User = get_user_model()
    try:
        user = User.objects.get(pk=user_pk)
    except User.DoesNotExist:
        request.session.flush()
        return JsonResponse({'success': False, 'error': 'User not found.'}, status=401)

    can_resend, wait_seconds, attempt_num, is_locked = MFAResendAttempt.can_resend(user)
    
    if is_locked:
        return JsonResponse({
            'success': False,
            'error': 'Too many resend attempts. Please sign in again.',
            'is_locked': True,
        }, status=429)
    
    if not can_resend:
        return JsonResponse({
            'success': False,
            'error': f'Please wait {int(wait_seconds)} seconds before requesting a new code.',
            'wait_seconds': int(wait_seconds),
        }, status=429)
    
    MFAResendAttempt.objects.create(user=user, attempt_number=attempt_num)
    token = issue_mfa_token(user)
    send_mfa_email(user, token)
    
    return JsonResponse({
        'success': True,
        'message': 'Code sent to your email.',
        'attempt_num': attempt_num,
    })
