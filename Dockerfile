FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONIOENCODING=utf-8 TZ=America/Argentina/Buenos_Aires SABUESO_HOME=/app
WORKDIR /app

COPY pyproject.toml README.md ./
COPY sabueso ./sabueso
RUN pip install --no-cache-dir .

# config/ y clientes/ se montan como volúmenes (ver docker-compose.yml) para poder editarlos sin reconstruir.
COPY config ./config
VOLUME ["/app/clientes"]

ENTRYPOINT ["sabueso"]
CMD ["--help"]
