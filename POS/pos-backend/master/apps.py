from django.apps import AppConfig


class MasterConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "master"
    verbose_name = "Master"

    def ready(self):
        from django.contrib.auth.signals import user_login_failed

        def login_gagal(sender, credentials, request=None, **kwargs):
            from config.catat import catat_keamanan
            catat_keamanan("login_gagal", request=request, sasaran=(credentials or {}).get("username", ""))

        user_login_failed.connect(login_gagal, weak=False, dispatch_uid="master.login_gagal")
