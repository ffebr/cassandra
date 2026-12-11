"""DocVault: PDF originals, owner isolation, signed downloads and CSV inventory."""

import csv
import io
import logging
import os
import re
from datetime import datetime, timezone
from typing import Annotated
from urllib.parse import quote, unquote
from uuid import uuid4

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import Depends, FastAPI, File, Header, HTTPException, UploadFile
from fastapi.responses import JSONResponse

app = FastAPI(title="DocVault", version="1.0.0")
BUCKET = os.environ.get("S3_BUCKET", "docvault")
TTL = 3600
LOGGER = logging.getLogger(__name__)


def make_client(endpoint):
    return boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=os.environ.get("S3_ACCESS_KEY", "minioadmin"),
        aws_secret_access_key=os.environ.get("S3_SECRET_KEY", "minioadmin"),
        region_name=os.environ.get("S3_REGION", "ru-central1"),
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            connect_timeout=5,
            read_timeout=30,
            retries={"max_attempts": 3, "mode": "standard"},
        ),
    )


s3 = make_client(os.environ.get("S3_ENDPOINT", "http://localhost:9000"))
# Подписываем сразу публичный endpoint: замена Host после подписи нарушает SigV4.
public_s3 = make_client(os.environ.get("S3_PUBLIC_ENDPOINT", "http://localhost:9000"))


def owner_key(x_api_key: Annotated[str | None, Header()] = None):
    if not x_api_key or re.fullmatch(r"[A-Za-z0-9_-]+", x_api_key) is None:
        raise HTTPException(401, detail="INVALID_API_KEY")
    return x_api_key


Owner = Annotated[str, Depends(owner_key)]


@app.exception_handler(BotoCoreError)
@app.exception_handler(ClientError)
async def storage_error(_request, exc):
    LOGGER.error("S3 request failed: %s", exc)
    return JSONResponse(status_code=503, content={"error": "STORAGE_UNAVAILABLE"})


def objects(prefix=""):
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=BUCKET, Prefix=prefix):
        yield from page.get("Contents", [])


def head_or_404(key):
    try:
        return s3.head_object(Bucket=BUCKET, Key=key)
    except ClientError as exc:
        if exc.response["Error"]["Code"] in {"404", "NoSuchKey", "NotFound"}:
            raise HTTPException(404, detail="DOCUMENT_NOT_FOUND") from exc
        raise


@app.post("/api/v1/documents", status_code=201)
def upload_document(owner: Owner, file: Annotated[UploadFile, File()]):
    filename = file.filename or ""
    if file.content_type != "application/pdf" or not filename.lower().endswith(".pdf"):
        return JSONResponse(status_code=415, content={"error": "UNSUPPORTED_FORMAT"})
    doc_id = str(uuid4())
    try:
        s3.upload_fileobj(
            file.file,
            BUCKET,
            f"docs/{owner}/originals/{doc_id}.pdf",
            ExtraArgs={
                "ContentType": "application/pdf",
                # HTTP/S3 metadata допускают ASCII. quote сохраняет кириллицу обратимо.
                "Metadata": {"owner": owner, "filename": quote(filename, safe=" ._-")},
                "Tagging": "type=original&visibility=private",
            },
        )
    finally:
        file.file.close()
    return {"doc_id": doc_id, "filename": filename}


@app.get("/api/v1/documents")
def list_documents(owner: Owner):
    documents = []
    for obj in objects(f"docs/{owner}/originals/"):
        if not obj["Key"].endswith(".pdf"):
            continue
        metadata = head_or_404(obj["Key"])["Metadata"]
        documents.append({
            "doc_id": obj["Key"].rsplit("/", 1)[-1][:-4],
            "filename": unquote(metadata.get("filename", "")),
            "size": obj["Size"],
            "uploaded_at": obj["LastModified"].astimezone(timezone.utc).isoformat(),
        })
    return {"documents": documents}


@app.get("/api/v1/documents/{doc_id}/url")
def document_url(doc_id: str, owner: Owner):
    # Фикстура contract.pdf тоже должна скачиваться; doc_id не обязан быть UUID.
    if re.fullmatch(r"[A-Za-z0-9_-]+", doc_id) is None:
        raise HTTPException(404, detail="DOCUMENT_NOT_FOUND")
    key = f"docs/{owner}/originals/{doc_id}.pdf"
    metadata = head_or_404(key)["Metadata"]
    if metadata.get("owner") != owner:
        raise HTTPException(403, detail="OWNER_MISMATCH")
    url = public_s3.generate_presigned_url(
        "get_object", Params={"Bucket": BUCKET, "Key": key}, ExpiresIn=TTL,
    )
    return {"url": url, "expires_in": TTL}


@app.post("/api/v1/analytics/rebuild")
def rebuild_analytics(owner: Owner):
    # По заданию это общий инвентарный отчёт, доступный с любым валидным API-Key.
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["owner", "type", "size_bytes"])
    for obj in objects():
        key = obj["Key"]
        head = head_or_404(key)
        segments = key.split("/")
        fallback_owner = segments[1] if len(segments) >= 4 and segments[0] == "docs" else ""
        tags = {tag["Key"]: tag["Value"] for tag in s3.get_object_tagging(
            Bucket=BUCKET, Key=key,
        )["TagSet"]}
        writer.writerow([
            head["Metadata"].get("owner", fallback_owner),
            tags.get("type", ""),
            head["ContentLength"],
        ])
    key = f"analytics/{datetime.now(timezone.utc):%Y-%m-%d}/audit_report.csv"
    s3.put_object(Bucket=BUCKET, Key=key, Body=output.getvalue().encode("utf-8"), ContentType="text/csv")
    return {"status": "ok", "key": key}
