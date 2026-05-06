from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.csrf import ensure_csrf_cookie


@ensure_csrf_cookie
def signin(request):
    if request.user.is_authenticated:
        return redirect("vfmSuite_home")

    error_message = None

    if request.method == "POST":
        username = request.POST.get("username", "").strip()
        password = request.POST.get("password", "")
        remember_me = request.POST.get("remember") == "on"
        next_url = request.POST.get("next") or request.GET.get("next") or reverse("vfmSuite_home")

        user = authenticate(request, username=username, password=password)
        if user is not None:
            login(request, user)
            if not remember_me:
                request.session.set_expiry(0)
            return redirect(next_url)

        error_message = "Invalid username or password."
        messages.error(request, error_message)

    return render(request, "auth/signin.html", {"error_message": error_message})


def signout(request):
    # Prefer POST for logout (CSRF-protected). Allow GET as a fallback
    # to avoid blocking development when CSRF token is missing.
    if request.method in ("POST", "GET"):
        logout(request)
    return redirect("signin")