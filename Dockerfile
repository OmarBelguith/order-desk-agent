FROM python:3.13-slim
WORKDIR /app
COPY pyproject.toml README.md ./
COPY orderdesk orderdesk
RUN pip install --no-cache-dir ".[postgres]" && useradd --create-home desk && mkdir /data && chown desk /data
USER desk
ENV ORDERDESK_DB=sqlite:////data/orderdesk.db
EXPOSE 8800
CMD ["uvicorn", "orderdesk.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8800"]
