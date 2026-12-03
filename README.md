# Jungle Ticker

## TODO

- Find source for market news to connect to sentiment model.
- Sounds
  - Download sounds
  - Create file store to serve sounds
  - Find endpoint library to play sounds
- Triggers
  - Define triggers for short term sounds like individual stock or sector changes.
  - Define sentiment range for looping background
- Access Controls
- Statistics
  - Define statistics to collect
  - Create endpoint to display statistics

## Design

Using [FinBERT Sentiment Regression](https://huggingface.co/peyterho/finbert-sentiment-regression) model to get market sentiment.

## Dependencies

This project uses Python 3.12. [Astral uv](https://github.com/astral-sh/uv) is being used to manage python dependencies.

## Deployment

Using kustomization.yaml and patch.yaml to have local setup separate from future Google Cloud deployment. See [Kustomize](https://kubernetes.io/docs/tasks/manage-kubernetes-objects/kustomization/)

### minikube

fish shell

```
# 1. Start Minikube with GPU support (if not already running)
minikube start --driver=docker --container-runtime=docker --gpus=all

# 2. Point fish at Minikube's Docker daemon and build the image
minikube docker-env --shell fish | source
docker build -t jungleticker:local .

# 3. Deploy the Minikube overlay
kubectl apply -k k8s/overlays/minikube

# 4. Watch startup (first boot downloads the FinBERT model)
kubectl rollout status deployment/jungleticker

# 5. Get the service URL and test
kubectl port-forward svc/jungleticker 8000:80

# 6. In second terminal
curl http://localhost:8000/healthz
curl -X POST http://localhost:8000/predict-sentiment \
  -H "Content-Type: application/json" \
  -d '{"text": "Revenue beat expectations by 12%."}'

```
