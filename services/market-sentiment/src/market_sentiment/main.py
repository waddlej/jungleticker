import logging
import os
import threading
from collections import deque
from datetime import UTC, datetime
from typing import Any

import torch
from fastapi import FastAPI, Query
from pydantic import BaseModel
from transformers import AutoModelForSequenceClassification, AutoTokenizer

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("market_sentiment")

app = FastAPI(title="JungleTicker Sentiment Engine")

MODEL_NAME = "peyterho/finbert-sentiment-regression"
WINDOW_SIZE = max(1, int(os.getenv("SENTIMENT_WINDOW_SIZE", "10")))

device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
logger.info("Loading %s on %s (window=%d)...", MODEL_NAME, device, WINDOW_SIZE)

# Load tokenizer and sequence classification regression head
tokenizer = AutoTokenizer.from_pretrained(MODEL_NAME)
model = AutoModelForSequenceClassification.from_pretrained(MODEL_NAME).to(device)
model.eval()

_history_lock = threading.Lock()
recent_sentiments: deque[dict[str, Any]] = deque(maxlen=WINDOW_SIZE)


class TextPayload(BaseModel):
    text: str


@app.get("/healthz")
def health():
    with _history_lock:
        count = len(recent_sentiments)
    return {
        "status": "ok",
        "device": str(device),
        "window_size": WINDOW_SIZE,
        "sample_count": count,
    }


@app.get("/last-sentiment")
def get_last_sentiment():
    with _history_lock:
        if not recent_sentiments:
            return {
                "text": None,
                "sentiment_score": None,
                "latest_score": None,
                "sample_count": 0,
                "scored_at": None,
            }
        latest = recent_sentiments[0]
        avg_score = sum(item["sentiment_score"] for item in recent_sentiments) / len(
            recent_sentiments
        )
        return {
            "text": latest["text"],
            "sentiment_score": round(avg_score, 4),
            "latest_score": latest["sentiment_score"],
            "sample_count": len(recent_sentiments),
            "scored_at": latest["scored_at"],
        }


@app.get("/recent-sentiments")
def get_recent_sentiments(limit: int = Query(default=10, ge=1, le=100)):
    with _history_lock:
        items = list(recent_sentiments)[:limit]
    avg_score = (
        round(sum(item["sentiment_score"] for item in items) / len(items), 4)
        if items
        else None
    )
    return {
        "count": len(items),
        "average_score": avg_score,
        "items": items,
    }


@app.post("/predict-sentiment")
def predict_sentiment(payload: TextPayload):
    inputs = tokenizer(
        payload.text,
        return_tensors="pt",
        truncation=True,
        padding=True,
        max_length=512,
    )
    inputs = {k: v.to(device) for k, v in inputs.items()}

    with torch.no_grad():
        outputs = model(**inputs)
        # Sequence regression models output logits of shape (batch_size, 1)
        sentiment_score = float(outputs.logits.squeeze().item())

    result = {
        "text": payload.text,
        "sentiment_score": sentiment_score,  # Continuous float score
        "scored_at": datetime.now(UTC).isoformat(),
    }
    with _history_lock:
        recent_sentiments.appendleft(result)

    logger.info("score=%+.4f | %s", sentiment_score, payload.text)

    return result
