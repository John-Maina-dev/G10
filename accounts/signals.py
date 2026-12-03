"""Signals keeping Django auth Groups synchronized with `User.role`."""

from django.contrib.auth.models import Group
from django.db.models.signals import post_save
from django.dispatch import receiver

from accounts.models import User, UserRole

ROLE_GROUP_NAMES = {label for _, label in UserRole.choices}


def sync_user_role_group(user: User) -> None:
    """Ensure the user belongs to the Django Group matching their active role."""
    target_group_name = user.get_role_display()
    target_group, _ = Group.objects.get_or_create(name=target_group_name)

    # Remove stale G-10 role groups while preserving any custom groups.
    stale_groups = user.groups.filter(name__in=ROLE_GROUP_NAMES).exclude(pk=target_group.pk)
    if stale_groups.exists():
        user.groups.remove(*stale_groups)

    if not user.groups.filter(pk=target_group.pk).exists():
        user.groups.add(target_group)


@receiver(post_save, sender=User)
def sync_role_group_on_user_save(sender, instance: User, raw: bool = False, **kwargs):
    """Automatically mirror `User.role` into Django's Group table."""
    if raw:
        return
    sync_user_role_group(instance)

