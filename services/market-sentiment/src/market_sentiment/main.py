import logging
from datetime import UTC, datetime
from typing import Any

import torch
from fastapi import FastAPI
from pydantic import BaseModel
from transformers import AutoModelForSequenceClassification, AutoTokenizer

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("market_sentiment")

app = FastAPI(title="JungleTicker Sentiment Engine")

MODEL_NAME = "peyterho/finbert-sentiment-regression"
device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
logger.info("Loading %s on %s...", MODEL_NAME, device)

# Load tokenizer and sequence classification regression head
tokenizer = AutoTokenizer.from_pretrained(MODEL_NAME)
model = AutoModelForSequenceClassification.from_pretrained(MODEL_NAME).to(device)
model.eval()

last_sentiment: dict[str, Any] | None = None


class TextPayload(BaseModel):
    text: str


@app.get("/healthz")
def health():
    return {"status": "ok", "device": str(device)}


@app.get("/last-sentiment")
def get_last_sentiment():
    if last_sentiment is None:
        return {"text": None, "sentiment_score": None, "scored_at": None}
    return last_sentiment


@app.post("/predict-sentiment")
def predict_sentiment(payload: TextPayload):
    global last_sentiment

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
    last_sentiment = result
    logger.info("score=%+.4f | %s", sentiment_score, payload.text)

    return result
