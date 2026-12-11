"""Additional checks against real HTTP API and MinIO; no S3 Select (criterion 10)."""

import csv
import http.client
import io
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from check import BUCKET, REST_API, s3c
from setup_storage import command, pdf

RESULTS = []


def verify(label, condition):
    assert condition, label
    RESULTS.append(label)
    print(f"[OK] {label}", flush=True)


def request(path, method="GET", key=None, data=None, headers=None):
    headers = dict(headers or {})
    if key is not None:
        headers["X-API-Key"] = key
    req = urllib.request.Request(REST_API + path, method=method, data=data, headers=headers)
    try:
        response = urllib.request.urlopen(req, timeout=30)
    except urllib.error.HTTPError as error:
        response = error
    with response:
        return response.code, json.loads(response.read())


def upload(owner, filename="document.pdf", content_type="application/pdf", body=None):
    boundary = uuid4().hex
    data = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; '
            f'filename="{filename}"\r\nContent-Type: {content_type}\r\n\r\n').encode()
    data += pdf("HTTP upload and conversion") if body is None else body
    data += f"\r\n--{boundary}--\r\n".encode()
    return request("/api/v1/documents", "POST", owner, data,
                   {"Content-Type": f"multipart/form-data; boundary={boundary}"})


def check_lifecycle(s3):
    rules = {rule["ID"]: rule for rule in s3.get_bucket_lifecycle_configuration(Bucket=BUCKET)["Rules"]}
    verify("lifecycle: exactly 3 enabled rules", len(rules) == 3 and all(
        rule["Status"] == "Enabled" for rule in rules.values()))
    old = rules["ExpireOldVersions"]
    verify("lifecycle: old versions under docs/ expire after 7 days",
           old["Filter"] == {"Prefix": "docs/"} and old["NoncurrentVersionExpiration"]["NoncurrentDays"] == 7)
    converted = rules["TransitionConverted"]
    verify("lifecycle: converted objects transition to COLD after 1 day",
           converted["Transitions"] == [{"Days": 1, "StorageClass": "COLD"}] and
           {"Key": "type", "Value": "converted"} in converted["Filter"]["And"]["Tags"])
    verify("lifecycle: remove expired delete markers under docs/",
           rules["RemoveExpiredDeleteMarkers"]["Expiration"] == {"ExpiredObjectDeleteMarker": True}
           and rules["RemoveExpiredDeleteMarkers"]["Filter"] == {"Prefix": "docs/"})
    output = command("mc", "ilm", "tier", "check", "local", "COLD")
    verify("COLD backend is reachable", "COLD" in output)


def main():
    s3 = s3c()
    command("mc", "alias", "set", "local", "http://minio:9000", "minioadmin", "minioadmin")
    check_lifecycle(s3)
    for key in (None, "has space", "path/escape", "..", ""):
        status, _ = request("/api/v1/documents", key=key)
        verify(f"API: invalid/missing API key {key!r} returns 401", status == 401)
    status, _ = upload(None)
    verify("API: upload without API key returns 401", status == 401)
    for path, method in (("/api/v1/documents/missing/url", "GET"), ("/api/v1/analytics/rebuild", "POST")):
        status, _ = request(path, method)
        verify(f"API: {method} {path} without key returns 401", status == 401)

    owner = "test-" + uuid4().hex[:8]
    for filename, content_type in (("wrong.txt", "application/pdf"), ("wrong.pdf", "text/plain")):
        status, response = upload(owner, filename, content_type)
        verify(f"API: reject {filename} with {content_type}",
               status == 415 and response == {"error": "UNSUPPORTED_FORMAT"})
    verify("API: rejected formats never reached S3",
           not s3.list_objects_v2(Bucket=BUCKET, Prefix=f"docs/{owner}/").get("Contents"))

    body = pdf("HTTP upload and conversion")
    status, response = upload(owner, "Договор 100%.pdf", body=body)
    verify("API: Unicode filename round trip, upload returns 201",
           status == 201 and response.get("filename") == "Договор 100%.pdf")
    doc_id = response["doc_id"]
    object_key = f"docs/{owner}/originals/{doc_id}.pdf"
    head = s3.head_object(Bucket=BUCKET, Key=object_key)
    tags = s3.get_object_tagging(Bucket=BUCKET, Key=object_key)["TagSet"]
    verify("S3: owner, filename, MIME and original/private tags persisted",
           head["Metadata"]["owner"] == owner and
           urllib.parse.unquote(head["Metadata"]["filename"]) == "Договор 100%.pdf" and
           head["ContentType"] == "application/pdf" and
           {"Key": "type", "Value": "original"} in tags and
           {"Key": "visibility", "Value": "private"} in tags)
    status, documents = request("/api/v1/documents", key=owner)
    listed = documents["documents"]
    verify("API: listing returns filename, exact size and date",
           status == 200 and len(listed) == 1 and listed[0]["doc_id"] == doc_id and
           listed[0]["filename"] == "Договор 100%.pdf" and listed[0]["size"] == len(body) and
           datetime.fromisoformat(listed[0]["uploaded_at"]).tzinfo is not None)
    status, foreign = request("/api/v1/documents", key=owner + "-other")
    verify("API: another owner has an empty list", status == 200 and foreign == {"documents": []})
    path = f"/api/v1/documents/{doc_id}/url"
    verify("API: another owner cannot obtain download URL", request(path, key=owner + "-other")[0] == 404)
    verify("API: missing document returns 404",
           request("/api/v1/documents/missing/url", key=owner)[0] == 404)
    status, signed = request(path, key=owner)
    url = urllib.parse.urlsplit(signed["url"])
    params = urllib.parse.parse_qs(url.query)
    verify("API: presigned URL uses public endpoint and TTL 3600",
           status == 200 and url.netloc == "localhost:9000" and signed["expires_in"] == 3600 and
           params["X-Amz-Expires"] == ["3600"] and bool(params["X-Amz-Signature"][0]))
    # Находимся в helper: соединение с minio, подписанный Host сохраняем как есть.
    connection = http.client.HTTPConnection("minio", 9000, timeout=10)
    connection.request("GET", url.path + "?" + url.query, headers={"Host": url.netloc})
    downloaded = connection.getresponse()
    verify("presigned URL actually downloads identical PDF bytes", downloaded.status == 200 and downloaded.read() == body)
    connection.close()
    txt_key = f"docs/{owner}/converted/text/{doc_id}.txt"
    for attempt in range(30):
        try:
            txt = s3.get_object(Bucket=BUCKET, Key=txt_key)
            break
        except s3.exceptions.NoSuchKey:
            if attempt == 29:
                raise
            time.sleep(1)
    verify("worker: extracted real text, owner and source metadata",
           b"HTTP upload and conversion" in txt["Body"].read() and
           txt["Metadata"]["owner"] == owner and txt["Metadata"]["source"] == doc_id)
    txt_tags = s3.get_object_tagging(Bucket=BUCKET, Key=txt_key)["TagSet"]
    verify("worker: converted/private tags", {"Key": "type", "Value": "converted"} in txt_tags and
           {"Key": "visibility", "Value": "private"} in txt_tags)
    # Проверяем явный 403, когда путь принадлежит владельцу, а metadata.owner другой.
    s3.put_object(Bucket=BUCKET, Key=f"docs/{owner}/originals/mismatch.pdf", Body=body,
                  ContentType="application/pdf", Metadata={"owner": "someone-else"})
    verify("API: owner metadata mismatch returns 403",
           request("/api/v1/documents/mismatch/url", key=owner)[0] == 403)

    for attempt in range(30):
        try:
            s3.head_object(Bucket=BUCKET, Key=f"docs/{owner}/converted/text/mismatch.txt")
            break
        except Exception:
            if attempt == 29:
                raise
            time.sleep(1)

    # Снимок всего текущего бакета; ожидаем ровно одну CSV-строку на объект.
    snapshot = []
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=BUCKET):
        snapshot.extend(page.get("Contents", []))
    status, rebuilt = request("/api/v1/analytics/rebuild", "POST", owner)
    verify("API: CSV report uses current UTC date", status == 200 and rebuilt == {
        "status": "ok", "key": f"analytics/{datetime.now(timezone.utc):%Y-%m-%d}/audit_report.csv"})
    report = s3.get_object(Bucket=BUCKET, Key=rebuilt["key"])["Body"].read().decode()
    reader = csv.DictReader(io.StringIO(report))
    rows = list(reader)
    verify("CSV: header and one row per object", reader.fieldnames == ["owner", "type", "size_bytes"]
           and len(rows) == len(snapshot))
    verify("CSV: original file metadata and exact size included", any(row == {
        "owner": owner, "type": "original", "size_bytes": str(len(body)),
    } for row in rows))
    # Удаляем все версии только собственного случайного тестового префикса.
    for page in s3.get_paginator("list_object_versions").paginate(Bucket=BUCKET, Prefix=f"docs/{owner}/"):
        versions = page.get("Versions", []) + page.get("DeleteMarkers", [])
        if versions:
            s3.delete_objects(Bucket=BUCKET, Delete={"Objects": [
                {"Key": obj["Key"], "VersionId": obj["VersionId"]} for obj in versions]})
    Path("/app/results/extra.json").write_text(json.dumps({
        "passed": len(RESULTS), "failed": 0, "checks": RESULTS,
    }, ensure_ascii=False, indent=2) + "\n")
    print(f"PASS={len(RESULTS)} FAIL=0", flush=True)


if __name__ == "__main__":
    main()
