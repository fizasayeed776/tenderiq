from django.contrib.auth import get_user_model
from django.db.models.signals import post_save
from django.dispatch import receiver

from .models import Workspace, WorkspaceMembership


@receiver(post_save, sender=get_user_model())
def create_user_workspace(sender, instance, created, **kwargs):
    if created:
        name = instance.get_full_name() or instance.username
        workspace = Workspace.objects.create(name=f"{name}'s workspace", owner=instance)
        WorkspaceMembership.objects.create(user=instance, workspace=workspace)
