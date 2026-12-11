"""Configure S3 and create repeatable fixtures. Run inside helper after helper reset."""

import json
import subprocess
import time
from pathlib import Path

from botocore.exceptions import ClientError

from check import BUCKET, s3c

ROOT = Path(__file__).resolve().parent
OWNER = "user-12345"
CONTRACT = f"docs/{OWNER}/originals/contract.pdf"


def command(*args):
    return subprocess.run(args, check=True, text=True, capture_output=True, timeout=60).stdout


def configure_infrastructure():
    command("mc", "alias", "set", "local", "http://minio:9000", "minioadmin", "minioadmin")
    command("mc", "alias", "set", "cold", "http://cold:9000", "minioadmin", "minioadmin")
    command("mc", "mb", "--ignore-existing", "cold/docvault-cold")
    tiers = command("mc", "ilm", "tier", "ls", "local")
    if "COLD" not in tiers:
        print(command(
            "mc", "ilm", "tier", "add", "minio", "local", "COLD", "--endpoint", "http://cold:9000",
            "--access-key", "minioadmin", "--secret-key", "minioadmin", "--bucket", "docvault-cold",
        ), flush=True)
    command("mc", "admin", "config", "set", "local", "notify_webhook:primary",
            "enable=on", "endpoint=http://worker:8090", "queue_limit=10000")
    # mc admin service restart без TTY не работает в этой версии mc.
    command("docker", "restart", "s3-minio")
    s3 = s3c()
    for _ in range(30):
        try:
            s3.head_bucket(Bucket=BUCKET)
            break
        except Exception:
            time.sleep(1)
    else:
        raise RuntimeError("MinIO did not become ready")
    events = command("mc", "event", "list", "local/docvault")
    if "arn:minio:sqs::primary:webhook" not in events:
        command("mc", "event", "add", "local/docvault", "arn:minio:sqs::primary:webhook",
                "--event", "put", "--prefix", "docs/", "--suffix", ".pdf")
    print("COLD tier, enabled webhook and ObjectCreated rule configured", flush=True)


def pdf(text):
    """One-page real PDF with correct xref offsets; only ASCII fixture text is used."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET\n".encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"endstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    data = b"%PDF-1.4\n"
    offsets = [0]
    for index, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data += f"{index} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(data)
    data += f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode()
    data += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets[1:])
    return data + f"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()


def put_pdf(s3, key, body, filename):
    return s3.put_object(
        Bucket=BUCKET, Key=key, Body=body, ContentType="application/pdf",
        Metadata={"owner": OWNER, "filename": filename},
        Tagging="type=original&visibility=private",
    )


def main():
    configure_infrastructure()
    s3 = s3c()
    s3.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
    s3.put_bucket_policy(Bucket=BUCKET, Policy=(ROOT / "policy.json").read_text())
    lifecycle = json.loads((ROOT / "lifecycle.json").read_text())
    s3.put_bucket_lifecycle_configuration(Bucket=BUCKET, LifecycleConfiguration=lifecycle)
    print("Versioning, public policy and 3 lifecycle rules configured", flush=True)
    s3.put_object(Bucket=BUCKET, Key="public/example.txt", Body=b"DocVault public example\n", ContentType="text/plain")
    for version in range(1, 4):
        response = put_pdf(s3, CONTRACT, pdf(f"Contract version {version}"), "contract.pdf")
        print(f"contract.pdf v{version}: {response['VersionId']}", flush=True)

    # Ждём обработки contract, чтобы не удалять источник до чтения воркером.
    for _ in range(30):
        try:
            s3.head_object(Bucket=BUCKET, Key=f"docs/{OWNER}/converted/text/contract.txt")
            break
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "404":
                raise
            time.sleep(1)
    else:
        raise RuntimeError("Worker did not convert contract.pdf")

    # 50 MiB, 10 частей по 5 MiB.
    total_size = 50 * 1024 * 1024
    base = pdf("Multipart PDF: 50 MiB")
    # Хвост после EOF допустим для чтения Poppler; PDF остаётся настоящим документом.
    body = base + b" " * (total_size - len(base))
    key = f"docs/{OWNER}/originals/big.pdf"
    upload = s3.create_multipart_upload(
        Bucket=BUCKET, Key=key, ContentType="application/pdf",
        Metadata={"owner": OWNER, "filename": "big.pdf"},
        Tagging="type=original&visibility=private",
    )["UploadId"]
    parts = []
    try:
        for start in range(0, len(body), 5 * 1024 * 1024):
            number = len(parts) + 1
            result = s3.upload_part(
                Bucket=BUCKET, Key=key, UploadId=upload, PartNumber=number,
                Body=body[start:start + 5 * 1024 * 1024],
            )
            parts.append({"PartNumber": number, "ETag": result["ETag"]})
        result = s3.complete_multipart_upload(
            Bucket=BUCKET, Key=key, UploadId=upload, MultipartUpload={"Parts": parts},
        )
    except Exception:
        s3.abort_multipart_upload(Bucket=BUCKET, Key=key, UploadId=upload)
        raise
    print(f"big.pdf: {len(body)} bytes, ETag={result['ETag']}", flush=True)
    marker = s3.delete_object(Bucket=BUCKET, Key=CONTRACT)
    assert marker.get("DeleteMarker"), marker
    print(f"contract.pdf delete marker: {marker['VersionId']}", flush=True)
    print("Ready: helper check versioning will restore contract.pdf by VersionId", flush=True)


if __name__ == "__main__":
    main()
