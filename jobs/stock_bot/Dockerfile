FROM public.ecr.aws/docker/library/python:3.13-slim-trixie

# Lambda runs the code as a user who can't read /root, so the browser goes here.
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/browsers

WORKDIR /app
COPY requirements.txt .
# Playwright's own Node program needs libatomic1, which this small image lacks.
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 \
    && pip install --no-cache-dir -r requirements.txt \
    && playwright install --with-deps --only-shell chromium \
    && rm -rf /var/lib/apt/lists/*
COPY *.py config.json ./

ENTRYPOINT ["python", "-m", "awslambdaric"]
CMD ["stock_bot.handler"]
