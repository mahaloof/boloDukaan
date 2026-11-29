FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN mkdir -p /data
ENV DATABASE_PATH=/data/bolodukaan.db PORT=5000
EXPOSE 5000
CMD ["python", "app.py"]
