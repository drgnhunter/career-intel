import logging
from pathlib import Path

from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import CandidateCV
from .serializers import CandidateCVUploadSerializer
from .services.cv_extractor import extract_cv_text
from .services.cv_analyser import analyse_cv_with_foundry
from apps.ai_agents.services.foundry_client import (
    compare_cv_to_linkedin_jobs,
    find_relevant_jobs_for_cv,
    enrich_discovered_linkedin_jobs,
    
)

logger = logging.getLogger(__name__)


class CVUploadView(APIView):
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        serializer = CandidateCVUploadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        uploaded = serializer.validated_data["file"]
        cv = CandidateCV.objects.create(
            file=uploaded,
            original_filename=Path(uploaded.name).name[:255],
        )

        try:
            cv.extracted_text = extract_cv_text(cv.file.path)
            cv.save(update_fields=["extracted_text"])
            analysis = analyse_cv_with_foundry(cv.extracted_text)
            cv.analysis = analysis
            cv.status = "analysed"
            cv.error_message = ""
            cv.save(update_fields=["analysis", "status", "error_message"])
            return Response({
                "success": True,
                "id": cv.id,
                "status": cv.status,
                "message": "CV uploaded and analysed successfully.",
                "analysis": cv.analysis,
            }, status=status.HTTP_201_CREATED)
        except Exception as exc:
            logger.exception("CV processing failed for CV id=%s", cv.id)
            cv.status = "failed"
            cv.error_message = str(exc)[:1000]
            cv.save(update_fields=["status", "error_message"])
            return Response({
                "success": False,
                "id": cv.id,
                "status": cv.status,
                "message": "The CV was received, but processing failed.",
                "error": "Check the Django server log for the processing error.",
            }, status=status.HTTP_502_BAD_GATEWAY)


class CVAnalysisDetailView(APIView):
    def get(self, request, pk):
        cv = get_object_or_404(CandidateCV, pk=pk)
        return Response({
            "id": cv.id,
            "filename": cv.original_filename,
            "uploaded_at": cv.uploaded_at,
            "status": cv.status,
            "analysis": cv.analysis,
            "message": cv.error_message if cv.status == "failed" else "",
        })


class CVTopLinkedInJobsMatchView(APIView):
    """
    Discover vacancies relevant to the role evidenced by the uploaded CV,
    then compare the CV only with listings marked ANALYSED.
    """
    def post(self, request, pk):
        cv = get_object_or_404(CandidateCV, pk=pk)

        if cv.status != "analysed" or not isinstance(cv.analysis, dict):
            return Response({
                "success": False,
                "error": "This CV has not been successfully analysed yet.",
            }, status=status.HTTP_409_CONFLICT)

        try:
            # Stage 1: Discover vacancies
            discovery = find_relevant_jobs_for_cv(cv.analysis, limit=10)

            jobs = discovery.get("jobs", [])

            print("\n========== JOB DISCOVERY DEBUG ==========")
            print("Discovery returned:", len(jobs), "jobs")
            print("Discovery counts:", discovery.get("counts"))
            print("First job:", jobs[0] if jobs else "NO JOBS RETURNED")
            print("=========================================\n")

            # Stage 2: Verify and enrich
            jobs = enrich_discovered_linkedin_jobs(jobs)

            print("\n========== JOB ENRICHMENT DEBUG ==========")
            print("Enrichment returned:", len(jobs), "jobs")
            print("==========================================\n")

            # Update discovery results and status counts
            discovery["jobs"] = jobs
            discovery["counts"] = {
                "discovered": sum(
                    job.get("status") == "DISCOVERED" for job in jobs
                ),
                "verified": sum(
                    job.get("status") == "VERIFIED" for job in jobs
                ),
                "analysed": sum(
                    job.get("status") == "ANALYSED" for job in jobs
                ),
                        }

            # Compare only after retrieval and status classification.
            report = compare_cv_to_linkedin_jobs(cv.analysis, jobs)

            # Keep response shape convenient for the existing React dashboard.
            return Response({
                "success": True,
                "cv_id": cv.id,
                "job_count": len(jobs),
                "market_scope": discovery.get("search_scope", "Global"),
                "candidate_location": discovery.get("candidate_location"),
                "target_role": discovery.get("target_role"),
                "related_roles": discovery.get("related_roles", []),
                "jobs": [{
                        "title": job.get("title"),
                        "company": job.get("company"),
                        "location": job.get("location"),
                        "url": job.get("linkedin_url") or job.get("source_url"),
                        "linkedin_url": job.get("linkedin_url"),
                        "source_url": job.get("source_url"),
                        "source_type": job.get("source_type"),
                        "status": job.get("status"),
                        "source": job.get("source"),
                        "full_description": job.get("full_description"),
                        "required_skills": job.get("required_skills", []),
                        "preferred_skills": job.get("preferred_skills", []),
                        "limitations": job.get("limitations", []),
                    } for job in jobs],
                "discovery": {
                    "counts": discovery.get("counts", {}),
                    "search_notes": discovery.get("search_notes", []),
                    "limitations": discovery.get("limitations", []),
                },
                "report": report,
            }, status=status.HTTP_200_OK)

        except Exception as exc:
            logger.exception(
                "CV-to-LinkedIn-job matching failed for CV id=%s", cv.id
            )
            return Response({
                "success": False,
                "error": (
                    "The Azure agent could not complete job discovery or "
                    "comparison. Check the Django server log for details."
                ),
            }, status=status.HTTP_502_BAD_GATEWAY)
