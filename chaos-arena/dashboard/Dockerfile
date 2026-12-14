FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /code

COPY requirements.txt /code/requirements.txt
RUN pip install --upgrade pip && pip install -r /code/requirements.txt

COPY . /code/dashboard

EXPOSE 8080

CMD ["uvicorn", "dashboard.main:app", "--host", "0.0.0.0", "--port", "8080"]
