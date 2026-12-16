@echo off
cd /d "%~dp0"
if not exist venv (python -m venv venv || py -m venv venv)
call venv\Scripts\activate
pip install -r requirements.txt
python manage.py migrate
echo.
echo Students: http://127.0.0.1:8000/     Admin: http://127.0.0.1:8000/admin/
python manage.py runserver --noreload
pause
