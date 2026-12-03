# Project Log

docker pull nvidia/cuda:13.5.0-cudnn-runtime-ubuntu26.04
minikube start --driver=docker --container-runtime=docker --gpus=all

uv add transformers accelerate bitsandbytes
uv add fastapi uvicorn transformers torch confluent-kafka requests

updated docker file to use a BuildKit uv cache to save rebuild time.
