from django.db import models


class CandidateCV(models.Model):
    STATUS_CHOICES = [
        ("uploaded", "Uploaded"),
        ("analysed", "Analysed"),
        ("failed", "Failed"),
    ]

    file = models.FileField(upload_to="candidate_cvs/%Y/%m/")
    original_filename = models.CharField(max_length=255)
    uploaded_at = models.DateTimeField(auto_now_add=True)
    extracted_text = models.TextField(blank=True)
    analysis = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="uploaded")
    error_message = models.TextField(blank=True)

    class Meta:
        ordering = ["-uploaded_at"]

    def __str__(self):
        return self.original_filename
