FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py .
COPY static static
ENV DOSY_DB=/data/dosy.db DOSY_USERS=/app/users.toml PYTHONUNBUFFERED=1
EXPOSE 8000
CMD ["waitress-serve", "--port=8000", "app:app"]
