FROM python:3.13-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN python -m pip install --no-cache-dir -r requirements.txt
COPY sentinel/ ./sentinel/
USER 10001:10001
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "sentinel.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
