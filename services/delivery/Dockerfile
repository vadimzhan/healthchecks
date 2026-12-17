FROM python:3.12-slim

RUN useradd --system delivery
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY delivery ./delivery

USER delivery
ENV PYTHONUNBUFFERED=1
EXPOSE 8100
# The same image runs the API (this command) and the worker (python -m delivery.worker)
CMD ["uvicorn", "--factory", "delivery.api:create_app", "--host", "0.0.0.0", "--port", "8100"]
