# selic_ingest.py
# -*- coding: utf-8 -*-
"""
Ingestão incremental da Selic diária (BCB SGS série 11, % ao dia) → tabela selic_daily.

- Primeira carga: a partir de 01/01/2024 (ou da aplicação mais antiga, se anterior)
- Execuções seguintes: apenas dias posteriores ao último já gravado
"""

import os
import sys
import json
from datetime import date, datetime, timedelta
from urllib.request import urlopen, Request
from urllib.error import HTTPError
import psycopg2

SERIES_URL = "https://api.bcb.gov.br/dados/serie/bcdata.sgs.11/dados?formato=json&dataInicial={ini}&dataFinal={fim}"
DEFAULT_START = date(2024, 1, 1)
MAX_SPAN_DAYS = 3650  # a API limita consultas de séries diárias a 10 anos

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql://budget_user:budget_pass_2026@localhost:5432/budget_db"
)


def log(msg):
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


def fetch(ini: date, fim: date):
    url = SERIES_URL.format(ini=ini.strftime("%d/%m/%Y"), fim=fim.strftime("%d/%m/%Y"))
    req = Request(url, headers={"User-Agent": "prumo-selic-ingest", "Accept": "application/json"})
    try:
        with urlopen(req, timeout=60) as response:
            return json.loads(response.read().decode("utf-8"))
    except HTTPError as e:
        # A API responde 404 quando não há dados no intervalo (ex.: fim de semana)
        if e.code == 404:
            return []
        raise


def main():
    conn = psycopg2.connect(DATABASE_URL)
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS selic_daily (
            date DATE PRIMARY KEY,
            rate NUMERIC(12,8) NOT NULL,
            ingested_at TIMESTAMPTZ DEFAULT now()
        )
    """)

    cur.execute("SELECT MIN(date), MAX(date) FROM selic_daily")
    have_min, have_max = cur.fetchone()

    start = DEFAULT_START
    try:
        cur.execute("SELECT MIN(application_date) FROM investments")
        first_app = cur.fetchone()[0]
        if first_app and first_app < start:
            start = first_app
    except psycopg2.Error:
        pass  # tabela investments ainda não existe

    today = date.today()
    ranges = []
    if have_min is None:
        ranges.append((start, today))
    else:
        if start < have_min:
            ranges.append((start, have_min - timedelta(days=1)))
        if have_max < today:
            ranges.append((have_max + timedelta(days=1), today))

    total = 0
    for ini, fim in ranges:
        while ini <= fim:
            chunk_end = min(fim, ini + timedelta(days=MAX_SPAN_DAYS))
            log(f"Buscando Selic {ini:%d/%m/%Y} → {chunk_end:%d/%m/%Y}")
            rows = fetch(ini, chunk_end)
            for r in rows:
                d = datetime.strptime(r["data"], "%d/%m/%Y").date()
                cur.execute(
                    "INSERT INTO selic_daily (date, rate) VALUES (%s, %s) "
                    "ON CONFLICT (date) DO UPDATE SET rate = EXCLUDED.rate",
                    (d, r["valor"].replace(",", ".")),
                )
            total += len(rows)
            ini = chunk_end + timedelta(days=1)

    cur.close()
    conn.close()
    log(f"✅ Selic: {total} dia(s) gravado(s)")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        log(f"❌ Erro na ingestão da Selic: {e}")
        sys.exit(1)
