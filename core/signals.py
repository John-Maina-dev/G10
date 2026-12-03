"""Signals for automatic constitution seeding after migrate and cache invalidation."""

from django.db.models.signals import post_delete, post_migrate, post_save
from django.dispatch import receiver

from core.models import ConstitutionSetting
from core.services import invalidate_constitution_cache, seed_constitution_settings


@receiver(post_save, sender=ConstitutionSetting)
@receiver(post_delete, sender=ConstitutionSetting)
def clear_constitution_cache_on_change(sender, **kwargs):
    """Invalidate cached constitution values whenever any setting changes."""
    invalidate_constitution_cache()


@receiver(post_migrate)
def auto_seed_constitution_after_migrate(sender, **kwargs):
    """Ensure all constitutional defaults exist automatically after `core` migrates."""
    if sender.name == "core":
        seed_constitution_settings()

