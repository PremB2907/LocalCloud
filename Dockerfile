FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt pyproject.toml ./
RUN pip install --no-cache-dir -r requirements.txt

COPY localcloud ./localcloud
COPY app ./app
COPY run.py ./

ENV LOCALCLOUD_HOST=0.0.0.0
ENV LOCALCLOUD_PORT=4566
ENV LOCALCLOUD_DATA_DIR=/data

EXPOSE 4566 5000
CMD ["python", "-m", "localcloud"]

