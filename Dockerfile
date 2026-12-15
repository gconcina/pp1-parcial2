# Imagen base de Python
FROM python:3.12-slim

# Evita archivos .pyc y buffer en logs
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

# Directorio de trabajo dentro del contenedor
WORKDIR /app

# ffmpeg es necesario para convertir audio del buscador por voz
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    && rm -rf /var/lib/apt/lists/*

# Instalar dependencias Python primero (aprovecha cache de Docker)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copiar modelo Vosk al contenedor (fuera de /app/instance para no chocar con volumen)
COPY instance/vosk-model-small-es-0.42 /opt/vosk-model
ENV VOSK_MODEL_PATH=/opt/vosk-model

# Copiar el código del proyecto
COPY . .

# Asegurar carpeta instance para DB/uploads
RUN mkdir -p instance/uploads

# Puerto de la app Flask
EXPOSE 5000

# Levanta la app escuchando en todas las interfaces (accesible por LAN)
CMD ["flask", "--app", "app", "run", "--host=0.0.0.0", "--port=5000"]
