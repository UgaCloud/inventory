#!/usr/bin/env bash
# Render build for the demo (render.yaml). Runs on every deploy.
set -o errexit

pip install --upgrade pip
grep -v -i '^mysqlclient' requirements.txt > /tmp/requirements-base.txt
pip install -r /tmp/requirements-base.txt -r requirements-render.txt

python manage.py collectstatic --no-input
python manage.py migrate --no-input

# Defaults (stores, payment methods, units, roles) and the sample business:
# both only add what is missing, so redeploys keep everything visitors entered
python manage.py load_defaults
python manage.py seed_demo
