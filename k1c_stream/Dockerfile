ARG BUILD_FROM
FROM $BUILD_FROM

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg python3 python3-websocket fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

COPY run.py /run.py
RUN chmod a+x /run.py

CMD ["python3", "/run.py"]
