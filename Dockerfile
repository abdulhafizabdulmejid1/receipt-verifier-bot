FROM python:3.12-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080

RUN apt-get update && apt-get install -y --no-install-recommends \
    tesseract-ocr \
    tesseract-ocr-eng \
    tesseract-ocr-amh \
    libglib2.0-0 \
    libgomp1 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && pip install --no-cache-dir --no-deps rapidocr-onnxruntime==1.4.4

# Fail loudly at build time if Tesseract, eng/amh traineddata, or QR/OCR libs are missing.
RUN set -e; \
    echo "=== Verifying Tesseract & QR/OCR Stack ==="; \
    tesseract --version; \
    LANGS="$(tesseract --list-langs)"; \
    echo "$LANGS"; \
    echo "$LANGS" | grep -Eq '^eng[[:space:]]*$' || { echo "ERROR: tesseract eng traineddata missing!" >&2; exit 1; }; \
    echo "$LANGS" | grep -Eq '^amh[[:space:]]*$' || { echo "ERROR: tesseract amh traineddata missing!" >&2; exit 1; }; \
    python -c "import zxingcpp, cv2, PIL, pytesseract; from rapidocr_onnxruntime import RapidOCR; RapidOCR(); print('Image stack OK: cv2=' + cv2.__version__)"

COPY . .

EXPOSE 8080

CMD ["python", "-u", "main.py"]
