import uvicorn


def main() -> None:
    uvicorn.run("market_indices.main:app", host="0.0.0.0", port=8002)
