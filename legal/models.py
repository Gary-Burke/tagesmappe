# legal/models.py
from django.db import models
from profiles.models import UserProfile


class LegalDocument(models.Model):
    class DocumentType(models.TextChoices):
        AGB = 'agb', 'AGB'
        DATENSCHUTZ = 'datenschutz', 'Datenschutzerklärung'
        AV_VERTRAG = 'av_vertrag', 'AV-Vertrag'

    document_type = models.CharField(
        max_length=30, choices=DocumentType.choices)
    version = models.CharField(max_length=20)
    effective_date = models.DateField()
    is_material_change = models.BooleanField(default=False)
    s3_path = models.CharField(max_length=500, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('document_type', 'version')

    def __str__(self):
        return f"{self.document_type} v{self.version} | {self.effective_date}"

    @classmethod
    def get_current(cls, document_type):
        """Returns the most recent active version of a given document type."""
        return cls.objects.filter(
            document_type=document_type
        ).order_by('-effective_date').first()


class ConsentRecord(models.Model):
    user_profile = models.ForeignKey(
        UserProfile, on_delete=models.PROTECT, related_name="consent_records")
    legal_document = models.ForeignKey(
        LegalDocument, on_delete=models.PROTECT)
    consented_at = models.DateTimeField(auto_now_add=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=500, null=True, blank=True)

    def __str__(self):
        return f"{self.user_profile} | {self.legal_document}"
