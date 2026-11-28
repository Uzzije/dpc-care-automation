"""Audit trail: record every signed-in request that touches patient data."""
from .models import AuditLog

AUDITED_PREFIXES = ("/requests", "/api/", "/ops", "/rates", "/admin/care/")


class AuditMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated and request.path.startswith(AUDITED_PREFIXES):
            AuditLog.objects.create(
                user=user, method=request.method, path=request.get_full_path()[:500],
                status_code=response.status_code,
            )
        return response
