ARG BUILD_FROM
FROM $BUILD_FROM

RUN apk add --no-cache ffmpeg py3-pip \
    && pip3 install --no-cache-dir websocket-client

COPY run.py /run.py
RUN chmod a+x /run.py

CMD ["python3", "/run.py"]
