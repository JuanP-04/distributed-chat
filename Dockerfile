FROM python:3.12.16-slim

# log sai na hora no docker logs / kubectl logs, sem ficar preso no buffer
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    WEB_CONCURRENCY=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# nao precisa rodar como root
RUN useradd --create-home --uid 1000 app
USER app

EXPOSE 5000

# workers vem do WEB_CONCURRENCY (o gunicorn le sozinho), da pra mudar no k8s sem rebuild.
# graceful-timeout curto porque as conexoes SSE nunca terminam sozinhas, senao o
# gunicorn fica 30s esperando elas toda vez que o container para
CMD ["gunicorn", "-k", "gevent", "--worker-connections", "1000", "--timeout", "0", "--graceful-timeout", "5", "--access-logfile", "-", "-b", "0.0.0.0:5000", "app:create_app()"]
