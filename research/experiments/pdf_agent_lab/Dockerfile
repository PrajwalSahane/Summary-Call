FROM python:3.13-slim
WORKDIR /opt/lab
COPY requirements.lock ./requirements.lock
RUN pip install --no-cache-dir --require-hashes -r requirements.lock
COPY source/ ./
RUN chmod -R a+rX /opt/lab
ENV PYTHONPATH=/opt/lab PYTHONDONTWRITEBYTECODE=1 PYTHON_DOTENV_DISABLED=1 HOME=/tmp
USER 65534:65534
ENTRYPOINT ["python", "-m", "experiments.pdf_agent_lab.worker"]
