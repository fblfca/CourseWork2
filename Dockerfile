# Образ веб-приложения и периодического сборщика мониторинга PostgreSQL.
# Использует зависимости pyproject.toml и исходные файлы каталога app;
# compose.yaml задаёт переменные подключения и отдельную команду сборщика.
# Запуск от непривилегированного пользователя не требует изменения исходников.
FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY pyproject.toml ./
COPY app ./app
RUN pip install --no-cache-dir . && useradd --create-home --uid 10001 monitor && mkdir /home/monitor/reports /home/monitor/copies && chown -R monitor:monitor /home/monitor

# База ожидается через Compose; сервер доступен на внутреннем порту 8000.
USER monitor
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "app.api:app", "--host", "0.0.0.0", "--port", "8000"]
