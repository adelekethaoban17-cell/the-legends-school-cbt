from django.shortcuts import render


def home(request):
    return render(request, "core/home.html")


def _error_page(request, status):
    return render(request, f"errors/{status}.html", status=status)


def bad_request(request, exception=None):
    return _error_page(request, 400)


def permission_denied(request, exception=None):
    return _error_page(request, 403)


def page_not_found(request, exception=None):
    return _error_page(request, 404)


def server_error(request):
    # Django logs the original exception through django.request before invoking this handler.
    return _error_page(request, 500)


def csrf_failure(request, reason=""):
    # Never return Django's CSRF diagnostic reason to an untrusted client.
    return _error_page(request, 403)
