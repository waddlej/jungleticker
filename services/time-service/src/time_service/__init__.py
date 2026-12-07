import uvicorn


def main() -> None:
    uvicorn.run("time_service.main:app", host="0.0.0.0", port=8005)
