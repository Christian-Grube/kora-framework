FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml README.md LICENSE NOTICE ./
COPY kora ./kora
# Database on PostgreSQL or SAP HANA Cloud: install the driver with the extra, for example  pip install ".[postgres]"
RUN pip install --no-cache-dir . && useradd --system --uid 10001 --no-create-home kora
COPY demo /app/demo
# KORA runs as its own user without root rights; it only writes to the data folder
# /app/company: the empty project of compose.company.yml, set up with the assistant in the dashboard
RUN mkdir -p /app/demo/data /app/shared /app/company/data && chown kora /app/demo/data /app/shared /app/company /app/company/data
ENV KORA_HOME=/app/demo KORA_PORT=8080
USER kora
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
  CMD python -c "import os,urllib.request as u; u.urlopen('http://127.0.0.1:'+os.environ.get('KORA_HEALTH_PORT',os.environ.get('KORA_PORT','8080'))+'/v1/health',timeout=4)"
CMD ["kora", "serve"]
