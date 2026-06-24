# escape=`
FROM mcr.microsoft.com/windows/servercore:ltsc2019

SHELL ["powershell", "-Command", "$ErrorActionPreference = 'Stop'; $ProgressPreference = 'SilentlyContinue';"]

# ---- Install Python 3.13 ----
RUN Invoke-WebRequest -Uri https://www.python.org/ftp/python/3.13.0/python-3.13.0-amd64.exe -OutFile python-installer.exe ; `
    Start-Process python-installer.exe -ArgumentList '/quiet InstallAllUsers=1 PrependPath=1 Include_test=0' -Wait ; `
    Remove-Item python-installer.exe

# ---- Install GTK3 runtime (Cairo/Pango/GDK-Pixbuf) required by WeasyPrint ----
# NOTE: third-party community build, not Microsoft-maintained. Verify this step
# succeeds and that WeasyPrint actually imports before relying on it (see notes below).
RUN Invoke-WebRequest -Uri https://github.com/tschoonj/GTK-for-Windows-Runtime-Environment-Installer/releases/download/2022-01-04/gtk3-runtime-3.24.31-2022-01-04-ts-win64.exe -OutFile gtk-installer.exe ; `
    Start-Process gtk-installer.exe -ArgumentList '/S' -Wait ; `
    Remove-Item gtk-installer.exe

# GTK3 installer typically installs to this path — add to PATH explicitly,
# since container processes don't inherit the installer's session PATH update.
RUN [Environment]::SetEnvironmentVariable('PATH', $env:PATH + ';C:\Program Files\GTK3-Runtime Win64\bin', 'Machine')

WORKDIR C:/app

ENV PYTHONDONTWRITEBYTECODE=1 `
    PYTHONUNBUFFERED=1 `
    PIP_NO_CACHE_DIR=1

COPY requirements.txt .
RUN pip install --upgrade pip ; pip install -r requirements.txt

COPY . .

RUN New-Item -ItemType Directory -Force -Path C:/app/staticfiles, C:/app/collected_static, C:/app/media | Out-Null

EXPOSE 8000

CMD ["python", "-m", "daphne", "-b", "0.0.0.0", "-p", "8000", "vfmSuite.asgi:application"]