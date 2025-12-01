FROM python:3.12-slim

# Рабочая директория внутри контейнера
WORKDIR /app

# Устанавливаем зависимости для psycopg2 и прочего
RUN apt-get update && apt-get install -y build-essential libpq-dev && rm -rf /var/lib/apt/lists/*

# Копируем requirements и ставим зависимости
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Копируем весь проект
COPY . .

# Переменные окружения по умолчанию (можно переопределить в docker-compose / на сервере)
ENV ENV=prod
ENV DATABASE_URL=sqlite:///./coffee_web.db

# Открываем порт
EXPOSE 8000

# Команда запуска uvicorn
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
