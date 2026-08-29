FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

ENV PYTHONUNBUFFERED=1
EXPOSE 8000

# Mount a volume at /app/data and set DATABASE_URL to a path under it if you
# need the SQLite DB to survive a container restart — see README "Deployment".
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
