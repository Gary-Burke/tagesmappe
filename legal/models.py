# legal/models.py
from django.db import models
from profiles.models import UserProfile


class ConsentRecord(models.Model):
    class DocumentType(models.TextChoices):
        AGB = 'agb', 'AGB'
        DATENSCHUTZ = 'datenschutz', 'Datenschutzerklärung'
        AV_VERTRAG = 'av_vertrag', 'AV-Vertrag'
        B2B = 'b2b', 'B2B-Nutzung'

    user_profile = models.ForeignKey(
        UserProfile, on_delete=models.PROTECT, related_name="consent_records")
    document_type = models.CharField(
        max_length=30, choices=DocumentType.choices)
    document_url = models.CharField(max_length=500)
    consented_at = models.DateTimeField(auto_now_add=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=500, null=True, blank=True)

    def __str__(self):
        return f"{self.user_profile} | {self.document_type} | {self.consented_at}"  # noqa