ARG PYTHON_IMAGE=python:3.11-slim
FROM ${PYTHON_IMAGE}
ARG PIP_INDEX_URL=https://pypi.org/simple
ARG INSTALL_OCR=false
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 ONTOLENS_ROOT=/app ONTOLENS_DB=/state/workbench.sqlite3 ONTOLENS_WORKSPACE_MODE=operational ONTOLENS_AUTH_FILE=/config/accounts.json ONTOLENS_SESSION_DB=/state/access.sqlite3
COPY pyproject.toml ./
COPY requirements/runtime-constraints.txt ./requirements/runtime-constraints.txt
RUN INSTALL_OCR=${INSTALL_OCR} python -c "import os, subprocess, sys, tomllib; p = tomllib.load(open('pyproject.toml', 'rb'))['project']; deps = p['dependencies'] + p['optional-dependencies']['workbench'] + p['optional-dependencies']['jev']; deps += p['optional-dependencies']['ocr'] if os.environ['INSTALL_OCR'].lower() == 'true' else []; subprocess.check_call([sys.executable, '-m', 'pip', 'install', '--no-cache-dir', '-c', 'requirements/runtime-constraints.txt', 'setuptools', 'wheel', *deps])"
COPY README.md ./
COPY src ./src
COPY data ./data
RUN pip install --no-cache-dir --no-deps --no-build-isolation . && useradd --uid 10001 --create-home ontolens && mkdir /state /config && chown ontolens:ontolens /state /config
USER ontolens
EXPOSE 8768
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8768/api/auth/session', timeout=3)"
CMD ["python", "-m", "uvicorn", "ontolens.web:create_app", "--factory", "--host", "0.0.0.0", "--port", "8768", "--no-proxy-headers"]
