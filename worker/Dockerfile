FROM python:3.12-slim

WORKDIR /app

COPY worker/requirements.txt .

RUN pip install --no-cache-dir -r requirements.txt

COPY worker/ ./worker/
COPY models/registry.yaml ./models/registry.yaml
COPY models/batch_table.yaml ./models/batch_table.yaml
COPY model/minilm.onnx ./model/minilm.onnx
COPY model/minilm.onnx.data ./model/minilm.onnx.data
COPY model/tokenizer/ ./model/tokenizer/
COPY model/reranker.onnx ./model/reranker.onnx
COPY model/reranker.onnx.data ./model/reranker.onnx.data
COPY model/reranker_tokenizer/ ./model/reranker_tokenizer/

# Everything the worker needs is in the image; never reach Hugging Face.
ENV HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1

WORKDIR /app/worker

EXPOSE 8000

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]