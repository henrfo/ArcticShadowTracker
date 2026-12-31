# Web server only: serves web/index.html + web/layers.json and passes the data files
# through from GitHub Pages (app.py). The data jobs run on GitHub Actions, not here.
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
RUN pip install --no-cache-dir flask gunicorn requests
COPY app.py visits.py ./
COPY web ./web
CMD ["gunicorn", "--bind", "0.0.0.0:8080", "--workers", "2", "--timeout", "60", "app:app"]
