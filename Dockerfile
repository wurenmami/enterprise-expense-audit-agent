FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    ERP_DB_PATH=/data/enterprise_erp.db

WORKDIR /app

RUN groupadd --gid 10001 erp \
    && useradd --uid 10001 --gid 10001 --create-home erp \
    && install -d -o erp -g erp /data \
    && install -o erp -g erp /dev/null /data/.keep

COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt

COPY app.py audit_agent.py init_db.py mcp_server.py run_eval.py eval_dataset.json ./
COPY docs/travel_policy_2026.txt ./docs/travel_policy_2026.txt
COPY .streamlit/config.toml ./.streamlit/config.toml

USER erp
EXPOSE 8501
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["python", "-c", "from urllib.request import urlopen; urlopen('http://127.0.0.1:8501/_stcore/health', timeout=4).close()"]

CMD ["sh", "-c", "python init_db.py && exec python -m streamlit run app.py --server.address=0.0.0.0 --server.port=8501 --server.headless=true --browser.gatherUsageStats=false"]
