"""OTLP/HTTP trace receiver: ``POST /v1/traces``.

Point any OpenTelemetry exporter at this server, for example::

    OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:8000
    OTEL_EXPORTER_OTLP_HEADERS=X-API-Key=<key>   # if LLMOBS_API_KEY is set
"""

import json
import logging
import zlib

from fastapi import APIRouter, HTTPException, Request, Response

from app.consumer import STREAM_KEY, redis_client
from app.otlp import parse_json, parse_protobuf, to_event

logger = logging.getLogger(__name__)
router = APIRouter(tags=["otlp"])

MAX_BODY = 10 * 1024 * 1024
MAX_DECOMPRESSED = 20 * 1024 * 1024
STREAM_MAXLEN = 50_000


async def _read_body(request: Request) -> bytes:
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MAX_BODY:
            raise HTTPException(413, "Payload too large")

    encoding = request.headers.get("content-encoding", "identity").lower()
    if encoding == "identity":
        return bytes(body)
    if encoding != "gzip":
        raise HTTPException(415, f"Unsupported content encoding: {encoding}")
    try:
        # Bounded, so a small "zip bomb" cannot exhaust memory.
        inflater = zlib.decompressobj(wbits=31)
        data = inflater.decompress(bytes(body), MAX_DECOMPRESSED)
    except zlib.error:
        raise HTTPException(400, "Invalid gzip data")
    if inflater.unconsumed_tail:
        raise HTTPException(413, "Payload too large")
    return data


@router.post("/v1/traces")
async def receive_traces(request: Request):
    content_type = request.headers.get("content-type", "").split(";")[0].strip()
    parsers = {"application/x-protobuf": parse_protobuf, "application/json": parse_json}
    if content_type not in parsers:
        raise HTTPException(415, "Send application/x-protobuf or application/json")

    body = await _read_body(request)
    try:
        events = [to_event(span) for span in parsers[content_type](body)]
    except Exception as error:
        logger.warning("Rejected OTLP payload: %s", error)
        raise HTTPException(400, "Could not parse OTLP payload")

    if events:
        try:
            async with redis_client() as redis, redis.pipeline(transaction=False) as pipe:
                for event in events:
                    pipe.xadd(
                        STREAM_KEY, {"data": json.dumps(event)},
                        maxlen=STREAM_MAXLEN, approximate=True,
                    )
                await pipe.execute()
        except Exception:
            logger.exception("Could not queue OTLP spans")
            raise HTTPException(503, "Ingestion unavailable, retry later")

    # An empty ExportTraceServiceResponse means everything was accepted.
    if content_type == "application/json":
        return Response("{}", media_type=content_type)
    return Response(b"", media_type=content_type)
