FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 TZ=Europe/Warsaw
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN mkdir -p /data/files
CMD ["sh", "start.sh"]
