# CutGuard AI web + worker image (the worker image only changes the command).
# Builds on linux/amd64 and linux/arm64 (e.g. ARM free-tier hosts).
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    CUTGUARD_MODEL_CACHE=/opt/cutguard/models \
    HF_HUB_OFFLINE=1
WORKDIR /app

RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg libgl1 libglib2.0-0 \
 && rm -rf /var/lib/apt/lists/*

# CPU-only PyTorch: avoids ~2.5 GB of unused CUDA libraries on a CPU server.
RUN pip install --no-cache-dir torch torchvision --index-url https://download.pytorch.org/whl/cpu
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Bake model weights into the image so no job depends on a runtime download.
ARG CUTGUARD_CLIP_REVISION=
ENV CUTGUARD_CLIP_REVISION=${CUTGUARD_CLIP_REVISION}
COPY config.py ./config.py
COPY scripts/fetch_models.py ./scripts/fetch_models.py
RUN HF_HUB_OFFLINE=0 python scripts/fetch_models.py

COPY . .
# Fail the build (not the first creator job) if the models cannot load offline.
RUN python scripts/check_models.py

EXPOSE 8501
CMD ["python", "-m", "streamlit", "run", "app.py", "--server.address=0.0.0.0", "--server.port=8501"]
