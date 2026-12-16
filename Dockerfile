FROM python:3.12-slim
WORKDIR /app

# O instalador do Playwright precisa da libatomic1, que não vem na imagem slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends libatomic1 \
 && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
# Instala as dependências e o Chromium usado para entrar no Telecontrol
RUN pip install --no-cache-dir -r requirements.txt \
 && python -m playwright install --with-deps chromium

COPY . .

# Sessão do Telecontrol e token do ML ficam em /data (monte um Volume do Railway aqui para sobreviver a reinícios)
ENV TELECONTROL_SESSAO=/data/telecontrol_sessao.json \
    ML_TOKEN_FILE=/data/ml_token.json \
    PYTHONUNBUFFERED=1
RUN mkdir -p /data

# O Railway informa a porta na variável PORT
CMD ["sh", "-c", "uvicorn app:app --host 0.0.0.0 --port ${PORT:-8000}"]
