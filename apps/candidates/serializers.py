from pathlib import Path
from rest_framework import serializers
from .models import CandidateCV


class CandidateCVUploadSerializer(serializers.ModelSerializer):
    # React sends the multipart field as "cv"; map it to the model's "file" field.
    cv = serializers.FileField(source="file", write_only=True)

    class Meta:
        model = CandidateCV
        fields = ["id", "cv", "original_filename", "uploaded_at", "status"]
        read_only_fields = ["id", "original_filename", "uploaded_at", "status"]

    def validate_cv(self, uploaded_file):
        suffix = Path(uploaded_file.name).suffix.lower()
        if suffix not in {".pdf", ".docx"}:
            raise serializers.ValidationError("Only PDF and DOCX files are supported.")
        if uploaded_file.size > 10 * 1024 * 1024:
            raise serializers.ValidationError("Maximum CV file size is 10 MB.")
        return uploaded_file
