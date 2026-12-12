FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && groupadd --system app && useradd --system --gid app --no-create-home app \
    && install -d -o app -g app /app/data /app/models
COPY app ./app
COPY ml ./ml
COPY --chown=app:app models ./models
COPY alembic.ini .
COPY migrations ./migrations
COPY scripts ./scripts
COPY tests ./tests
COPY pytest.ini docker-compose.yml .
USER app
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
