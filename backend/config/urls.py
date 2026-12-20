"""URL configuration for config project."""

from django.conf import settings
from django.contrib import admin
from django.http import HttpResponse
from django.urls import path, re_path

from routing_api.views import analyze_routes_view, route_checkpoints_view


def serve_spa(request):
    """Serve the built React/Vite index.html for all non-API routes."""
    index_path = settings.FRONTEND_DIST_DIR / 'index.html'
    if not index_path.is_file():
        return HttpResponse(
            'Frontend build not found. Run "npm --prefix frontend run build" first.',
            status=503,
            content_type='text/plain; charset=utf-8',
        )
    return HttpResponse(
        index_path.read_bytes(),
        content_type='text/html; charset=utf-8',
    )


urlpatterns = [
    path('admin/', admin.site.urls),
    path('api/route-checkpoints/', route_checkpoints_view, name='route-checkpoints'),
    path('api/analyze-routes/', analyze_routes_view, name='analyze-routes'),
    # SPA fallback for any path outside /api/, /admin/, and /static/.
    re_path(r'^(?!api/|admin/|static/).*$', serve_spa, name='spa-fallback'),
]
