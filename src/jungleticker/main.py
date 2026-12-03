import torch
from fastapi import FastAPI
from pydantic import BaseModel
from transformers import AutoModelForSequenceClassification, AutoTokenizer

app = FastAPI(title="JungleTicker Sentiment Engine")

MODEL_NAME = "peyterho/finbert-sentiment-regression"
device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
print(f"Loading {MODEL_NAME} on {device}...")

# Load tokenizer and sequence classification regression head
tokenizer = AutoTokenizer.from_pretrained(MODEL_NAME)
model = AutoModelForSequenceClassification.from_pretrained(MODEL_NAME).to(device)
model.eval()


class TextPayload(BaseModel):
    text: str


@app.get("/healthz")
def health():
    return {"status": "ok", "device": str(device)}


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
        sentiment_score = outputs.logits.squeeze().item()

    return {
        "text": payload.text,
        "sentiment_score": float(sentiment_score),  # Continuous float score
    }
