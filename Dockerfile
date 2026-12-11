FROM python:3.12-slim
WORKDIR /app
COPY . .
ENV HOST=0.0.0.0 DATA_DIR=/data PYTHONUNBUFFERED=1
CMD ["python3", "desk.py"]
