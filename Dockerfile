FROM python:3.11-slim

WORKDIR /app
COPY server.py router.py gemini_client.py whatsapp_client.py memory_engine.py ./
COPY static ./static

ENV HOST=0.0.0.0
ENV PORT=8080
EXPOSE 8080

CMD ["python3", "server.py"]
