# legal/models.py
from django.db import models
from profiles.models import UserProfile


class ConsentRecord(models.Model):

    user_profile = models.ForeignKey(
        UserProfile, on_delete=models.PROTECT, related_name="consent_records")
    document_type = models.CharField(max_length=80)
    document_hash = models.CharField(max_length=64, blank=True, default="")
    document_url = models.CharField(max_length=500)
    consented_at = models.DateTimeField(auto_now_add=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=500, null=True, blank=True)

    def save(self, *args, **kwargs):
        # The User-Agent header comes from the browser unchecked; a longer
        # one than the column would make PostgreSQL reject the record.
        if self.user_agent:
            max_length = self._meta.get_field("user_agent").max_length
            self.user_agent = self.user_agent[:max_length]
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.user_profile} | {self.document_type} | {self.consented_at}"  # noqa


class ConsentArchive(models.Model):
    """
    Proof of consent kept after an account is purged. Deliberately has
    NO foreign keys, so deleting users/profiles never touches it.
    Read-only in the admin and visible to superusers only
    (ConsentArchiveAdmin), not used in any view or template.
    """
    email = models.EmailField()
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    document_type = models.CharField(max_length=80)
    document_hash = models.CharField(max_length=64, blank=True, default="")
    consented_at = models.DateTimeField()
    account_locked_at = models.DateTimeField()
    archived_at = models.DateTimeField(auto_now_add=True)


class LegalTextSnapshot(models.Model):
    """The exact text behind a document hash, stored once per hash."""
    doc_type = models.CharField(max_length=80)
    text_hash = models.CharField(max_length=64, unique=True)
    text = models.TextField()
    first_seen = models.DateTimeField(auto_now_add=True)
