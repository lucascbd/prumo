FROM python:3.13-slim

WORKDIR /app

# Dependências de sistema (psycopg2 precisa de libpq, psql para seed)
RUN apt-get update && apt-get install -y --no-install-recommends \
    libpq-dev \
    postgresql-client \
    cron \
    && rm -rf /var/lib/apt/lists/*

# Instalar dependências Python
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copiar código (firebase-credentials.json NÃO incluído — vem por volume)
COPY config.py database.py models.py main.py \
     expense_service.py firebase_service.py audit_service.py investment_service.py \
     generate_recurring.py send_reminders.py \
     ipca_ingest.py selic_ingest.py close_faturas.py \
     cron_entrypoint.sh ./

RUN chmod +x /app/cron_entrypoint.sh

# Alembic (migrações versionadas) — necessário para `alembic upgrade head` no container
COPY alembic.ini ./
COPY migrations/ ./migrations/

COPY seeds/ ./seeds/

# Criar diretório de ícones e copiar os ícones iniciais (library)
RUN mkdir -p /app/icons/library /app/icons/uploads
COPY icons/library/ /app/icons/library/

EXPOSE 8000

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2"]
