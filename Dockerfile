FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY pyproject.toml ./
COPY pomogi ./pomogi
COPY migrations ./migrations
COPY alembic.ini ./
RUN pip install .

# Хостинг передаёт порт в переменной PORT
CMD ["sh", "-c", "alembic upgrade head && python -m pomogi.bot.app"]
