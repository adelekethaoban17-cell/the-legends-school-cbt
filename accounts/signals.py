from django.contrib.auth import get_user_model
from django.db.models.signals import post_save
from django.dispatch import receiver

from .models import UserProfile


@receiver(post_save, sender=get_user_model())
def create_user_profile(sender, instance, created, **kwargs):
    if created:
        role = (
            UserProfile.Role.ADMINISTRATOR
            if instance.is_superuser
            else UserProfile.Role.STUDENT
        )
        UserProfile.objects.create(user=instance, role=role)
