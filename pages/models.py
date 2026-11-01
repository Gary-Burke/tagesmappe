from django.db import models


class IndexNowSubmission(models.Model):
    """
    The last <lastmod> of a page that was reported to IndexNow, so each
    change is reported once (pages/indexnow.py).
    """
    url = models.URLField(max_length=500, unique=True)
    lastmod = models.DateField()
    submitted_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.url} ({self.lastmod})"
