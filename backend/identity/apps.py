from django.apps import AppConfig


class IdentityConfig(AppConfig):
    name = 'identity'

    def ready(self):
        from django.contrib.auth.signals import user_logged_in
        from .sessions import bind_identity
        user_logged_in.connect(bind_identity, dispatch_uid='identity.bind_session_revision')
