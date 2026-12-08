import uvicorn


def main() -> None:
    uvicorn.run("stock_anomalies.main:app", host="0.0.0.0", port=8007)
