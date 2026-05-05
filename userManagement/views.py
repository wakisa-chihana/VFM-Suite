from django.shortcuts import render
from django.http import HttpResponseForbidden



def signin(request):
    
    return render(request, 'auth/signin.html')