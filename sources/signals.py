from django.db import transaction
from django.db.models.signals import post_delete
from django.dispatch import receiver

from .models import SourceMaterial


@receiver(post_delete, sender=SourceMaterial)
def delete_private_file(sender, instance, **kwargs):
    if instance.file:
        storage, name = instance.file.storage, instance.file.name
        # The row is already gone, so a storage failure is logged, not returned to the client.
        transaction.on_commit(lambda: storage.delete(name), robust=True)
