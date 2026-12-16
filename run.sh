#!/usr/bin/env bash
cd "$(dirname "$0")"
PY=$(command -v python3 || command -v python)
[ -d venv ] || "$PY" -m venv venv
source venv/bin/activate
pip install -r requirements.txt
python manage.py migrate
echo
echo "Students: http://127.0.0.1:8000/     Admin: http://127.0.0.1:8000/admin/"
python manage.py runserver --noreload
