from django.apps import AppConfig


class DataMigrationConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "data_migration"
    verbose_name = "Existing Records & Data Migration"

