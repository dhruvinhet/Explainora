# syntax=docker/dockerfile:1.7

FROM node:22-bookworm-slim AS frontend-build
WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci
COPY frontend/ ./
ARG VITE_SUPABASE_URL
ARG VITE_SUPABASE_PUBLISHABLE_KEY
ARG VITE_PUBLIC_DEMO_URL
ARG VITE_PUBLIC_DEMO_POSTER_URL
ARG VITE_PUBLIC_DEMO_TITLE
ENV VITE_SUPABASE_URL=${VITE_SUPABASE_URL} \
    VITE_SUPABASE_PUBLISHABLE_KEY=${VITE_SUPABASE_PUBLISHABLE_KEY} \
    VITE_PUBLIC_DEMO_URL=${VITE_PUBLIC_DEMO_URL} \
    VITE_PUBLIC_DEMO_POSTER_URL=${VITE_PUBLIC_DEMO_POSTER_URL} \
    VITE_PUBLIC_DEMO_TITLE=${VITE_PUBLIC_DEMO_TITLE}
RUN npm run build

# The narrator (Kokoro-82M, Apache-2.0) is deliberately not stored in Git.
# Pin both downloads to immutable release URLs and verify their content in
# BuildKit so an upstream change cannot silently alter production narration.
# The graph is then given one extra output (its existing phoneme-duration
# tensor, see word_timing.derive_timed_model) so narration carries word
# timings; the audio it produces is identical. Only the derived copy ships.
FROM python:3.12-slim-bookworm AS voices
WORKDIR /voices
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install onnx==1.23.2 ml_dtypes==0.7.0 numpy==2.5.3 protobuf==7.36.1 typing_extensions==4.16.0
ADD --checksum=sha256:7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5 \
    https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx \
    /voices/kokoro-v1.0.onnx
COPY word_timing.py /voices/
RUN python -c "from pathlib import Path; from word_timing import derive_timed_model; derive_timed_model(Path('kokoro-v1.0.onnx'), Path('kokoro-v1.0-timed.onnx'))" \
    && rm kokoro-v1.0.onnx

FROM python:3.12-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1 \
    PIP_NO_CACHE_DIR=1 \
    APP_ENV=production \
    JOB_EXECUTION_MODE=queue \
    USE_STREAMING=0 \
    TTS_BACKEND=kokoro \
    KOKORO_MODEL=/app/voices/kokoro-v1.0.onnx \
    KOKORO_TIMED_MODEL=/app/voices/kokoro-v1.0.onnx \
    KOKORO_VOICES=/app/voices/voices-v1.0.bin \
    KOKORO_VOICE=af_heart \
    ESPEAK_BIN=espeak-ng \
    FFMPEG_BIN=ffmpeg \
    FFPROBE_BIN=ffprobe \
    HOME=/home/pencilvid \
    OUTPUT_DIR=/app/outputs \
    WORK_DIR=/app/work \
    DOC_UPLOAD_DIR=/app/work/uploads \
    ICON_CACHE_DIR=/app/work/icon_cache \
    RUN_LOGS_DIR=/app/work/logs/runs \
    MEDIA_CACHE_DIR=/app/work/media_cache \
    FASTEMBED_CACHE_PATH=/app/models/fastembed

RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates \
      dumb-init \
      espeak-ng \
      ffmpeg \
      fonts-dejavu-core \
      fonts-inter \
      fonts-liberation \
      libcairo2 \
      libpango-1.0-0 \
      libpangocairo-1.0-0 \
      librsvg2-bin \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt requirements.lock ./
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install --upgrade pip && pip install -r requirements.lock

RUN mkdir -p /app/voices
# Same path as before, so existing KOKORO_MODEL overrides keep working.
COPY --from=voices /voices/kokoro-v1.0-timed.onnx /app/voices/kokoro-v1.0.onnx
ADD --checksum=sha256:bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d \
    https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin \
    /app/voices/voices-v1.0.bin

# The media gate's CLIP ViT-B/32 (ONNX, MIT) is fetched once at build time so
# the first job does not wait on Hugging Face and the runtime needs no write
# access to the model cache. (At runtime a missing model only disables the
# gate: every scene then keeps the scene-program path.)
RUN mkdir -p /app/models/fastembed && python -c "from fastembed import ImageEmbedding, TextEmbedding; ImageEmbedding('Qdrant/clip-ViT-B-32-vision'); TextEmbedding('Qdrant/clip-ViT-B-32-text')" \
    && chmod -R a+rX /app/models

COPY --chown=10001:10001 . .
COPY --from=frontend-build --chown=10001:10001 /build/frontend/dist /app/frontend/dist
RUN mkdir -p /home/pencilvid /app/work/uploads /app/work/icon_cache \
      /app/work/logs/runs /app/work/media_cache /app/outputs \
    && chmod 0444 /app/voices/* \
    && chown -R 10001:10001 /home/pencilvid /app/work /app/outputs

USER 10001:10001
EXPOSE 5000
ENTRYPOINT ["/usr/bin/dumb-init", "--"]
CMD ["sh", "-c", "exec gunicorn --bind 0.0.0.0:${PORT:-5000} --workers ${WEB_WORKERS:-2} --threads ${WEB_THREADS:-4} --timeout ${WEB_TIMEOUT_SECONDS:-120} --graceful-timeout 30 --access-logfile - --error-logfile - app:app"]
