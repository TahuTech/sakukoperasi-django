FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
# Image ini selalu memakai PostgreSQL (default aplikasi: SQLite untuk mode lokal).
ENV DB_ENGINE=postgresql

WORKDIR /app

COPY requirements.txt requirements-local.txt /app/
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY . /app

EXPOSE 8000

ENTRYPOINT ["/bin/sh", "/app/entrypoint.sh"]
