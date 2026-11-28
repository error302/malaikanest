from django.db.models.signals import post_save
from django.dispatch import receiver

from .models import Order


@receiver(post_save, sender=Order)
def order_received(sender, instance, created, **kwargs):
    if created and instance.customer_email:
        from apps.core.transactional_email import queue

        queue("order_confirmation", instance.pk)
