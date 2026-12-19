from django.contrib.auth import logout
from django.contrib.auth.models import AnonymousUser
from django.db import transaction
from django.http import JsonResponse

from .models import IdentityState, UserDeletion, VoluntaryMFA
from .mfa import managed_session_allowed


def bind_identity(sender, request, user, **kwargs):
    if request is None:
        return
    # Serialize login stamping with the controlled identity transition.
    with transaction.atomic():
        subject = user.__class__.objects.select_for_update().get(pk=user.pk)
        if not subject.is_active or UserDeletion.objects.filter(user=subject).exists():
            logout(request)
            return
        revision = getattr(request, '_managed_identity_revision', None)
        if not managed_session_allowed(user.pk, revision):
            logout(request)
            return
        state, _ = IdentityState.objects.get_or_create(user=subject)
        factor = VoluntaryMFA.objects.select_for_update().filter(user=subject).first()
        factor_revision = factor.revision if factor is not None else 1
        if (factor is not None and factor.enabled
                and getattr(request, '_voluntary_mfa_verified', None)
                != (subject.pk, factor.revision, state.revision)):
            logout(request)
            return
        request.session['identity_revision'] = state.revision
        # Legacy key: current managed lifecycle revision, not an MFA claim.
        request.session['mfa_revision'] = revision
        request.session['voluntary_mfa_revision'] = factor_revision


class IdentitySessionMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = request.user
        if user.is_authenticated:
            from .voluntary_mfa import voluntary_session_allowed
            revision = request.session.get('identity_revision')
            if (type(revision) is not int or not IdentityState.objects.filter(
                    user_id=user.pk, user__is_active=True, revision=revision).exists()
                    or UserDeletion.objects.filter(user_id=user.pk).exists()
                    or not managed_session_allowed(user.pk, request.session.get('mfa_revision'))
                    or not voluntary_session_allowed(user.pk, request.session.get('voluntary_mfa_revision'))):
                logout(request)
                request.user = AnonymousUser()
            else:
                user._identity_revision = revision
                user._mfa_revision = request.session.get('mfa_revision')
                user._voluntary_mfa_revision = request.session.get('voluntary_mfa_revision')
                from .break_glass import restrict_break_glass_http
                denied = restrict_break_glass_http(request)
                if denied is not None:
                    logout(request)
                    return denied
                if (request.path_info.startswith('/api/')
                        and request.path_info not in {
                            '/api/identity/me/', '/api/identity/csrf/', '/api/identity/password/',
                            '/api/identity/logout/', '/api/identity/login/', '/api/identity/mfa/challenge/',
                            '/api/installation/status/'}
                        and IdentityState.objects.filter(user_id=user.pk, must_change_password=True).exists()):
                    response = JsonResponse({'detail': 'password_change_required'}, status=403)
                    response['Cache-Control'] = 'private, no-store'
                    return response
        return self.get_response(request)
