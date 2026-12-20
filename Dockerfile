FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml README.md LICENSE NOTICE ./
COPY kora ./kora
RUN pip install --no-cache-dir .
COPY demo /app/demo
ENV KORA_HOME=/app/demo KORA_PORT=8080
EXPOSE 8080
CMD ["kora", "serve"]
