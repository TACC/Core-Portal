from django.apps import AppConfig


class PublicDataConfig(AppConfig):
    name = "portal.apps.public_data"

    def ready(self):
        from portal.apps.public_data import checks  # noqa: F401 -- registers the system checks
