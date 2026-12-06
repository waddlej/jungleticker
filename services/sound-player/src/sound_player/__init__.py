import uvicorn


def main() -> None:
    uvicorn.run("sound_player.main:app", host="0.0.0.0", port=8004)
