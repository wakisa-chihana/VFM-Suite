from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.csrf import ensure_csrf_cookie


@ensure_csrf_cookie
def signin(request):
    if request.user.is_authenticated:
        return redirect("vfmSuite_home")

    next_url = request.POST.get("next") or request.GET.get("next") or reverse("vfmSuite_home")
    username = ""

    if request.method == "POST":
        username = request.POST.get("username", "").strip()
        password = request.POST.get("password", "")
        remember_me = request.POST.get("remember") == "on"

        user = authenticate(request, username=username, password=password)
        if user is not None:
            login(request, user)
            if not remember_me:
                request.session.set_expiry(0)
            return redirect(next_url)

        messages.error(request, "Invalid username or password.")

    return render(
        request,
        "auth/signin.html",
        {
            "next_url": next_url,
            "username": username,
        },
    )


def signout(request):
    
    if request.method in ("POST", "GET"):
        logout(request)
    return redirect("signin")