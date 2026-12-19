from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/agent/", include("apps.ai_agents.urls")),
    path("api/cv/", include("apps.candidates.urls")),
]
