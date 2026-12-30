FROM public.ecr.aws/docker/library/debian:trixie-slim

# LibreOffice Calc without its windows, the package that lets Python control it, and
# fonts as wide as Arial and Calibri
RUN apt-get update \
    && apt-get install --yes --no-install-recommends \
        libreoffice-calc-nogui python3-uno python3-pip fonts-liberation fonts-crosextra-carlito \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --break-system-packages -r requirements.txt
COPY run_macro.py .

ENTRYPOINT ["python3", "-m", "awslambdaric"]
CMD ["run_macro.handler"]
