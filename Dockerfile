FROM python:3.12-slim

WORKDIR /srv
# Set SECRET_KEY and STAFF_PASSWORD on the host; the app refuses nothing without them
# but the staff pages would be open to anyone who finds the address.
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    DATABASE=/data/courtside.sqlite PORT=8000 HOSTED=1

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY run.py .

# The SQLite file lives in /data. Attach a Railway Volume mounted at /data so events survive redeploys.
RUN mkdir -p /data

EXPOSE 8000
CMD ["python", "run.py"]
