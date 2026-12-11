# I pin the runtime to Python 3.12 and keep bytecode from polluting the image.
FROM python:3.12-slim

# I disable local bytecode caching and make logs show up immediately in the container.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8000

# I keep the app in one predictable working folder inside the image.
WORKDIR /srv/billguard
# I copy the package metadata first so dependency installation follows a stable setup.
COPY pyproject.toml README.md ./
COPY app ./app
# I install BillGuard from the local project instead of using a separate source checkout.
RUN pip install --no-cache-dir .

EXPOSE 8000
# I let the PORT setting choose the listening port while keeping FastAPI on 0.0.0.0.
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT}"]

