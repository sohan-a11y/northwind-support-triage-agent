#!/usr/bin/env bash
# Idempotent setup on an Ubuntu VM (OCI A1/E-series). Run from the repo directory on the VM:
#   bash deploy/setup_vm.sh
# Expects .env with LLM_API_KEY (or OPENCODE_API_KEY) already present (chmod 600). Serves on 127.0.0.1:8000;
# put Caddy/nginx in front, or open port 8000 in the OCI security list for a quick demo.
set -euo pipefail
python3 -m venv --help >/dev/null 2>&1 || (sudo apt-get update -y && sudo apt-get install -y python3-venv python3-pip)
python3 -m venv .venv
.venv/bin/pip install -q -r requirements-ml.txt
# Pre-download the embedding model (~120 MB) so the first request isn't slow.
.venv/bin/python -c "from triage.retrieval import FastEmbedEmbeddings as E;E(cache_dir='.cache/models').embed_query('warm')" \
  || echo "embedding model unavailable: hybrid retrieval will run as BM25 only"
mkdir -p .cache && chmod 600 .env
sudo cp deploy/triage.service /etc/systemd/system/triage.service
sudo sed -i "s#/home/ubuntu/support-triage-agent#$(pwd)#g; s#User=ubuntu#User=$(whoami)#" /etc/systemd/system/triage.service
sudo systemctl daemon-reload && sudo systemctl enable --now triage && sleep 2
curl -fsS http://127.0.0.1:8000/api/health && echo && echo "triage service is up"
