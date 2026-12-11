"""Real EC test: non-empty S3 bytes before/after deletion of this lab's drive3."""

import hashlib
import json
import shutil
import time
from pathlib import Path

from check import BUCKET, s3c
from setup_storage import command, pdf


def main():
    # Разрешаем удаление только явно смонтированного диска этого стенда.
    target = Path("/app/drive3")
    if target.resolve() != target or not Path("/app/compose.yaml").is_file():
        raise RuntimeError("Run only inside the homework helper container")
    mounts = json.loads(command("docker", "inspect", "s3-minio"))[0]["Mounts"]
    mount = next(item for item in mounts if item["Destination"] == "/data3")
    source = mount["Source"].replace("\\", "/").rstrip("/")
    if not source.endswith("/hw5/drive3"):
        raise RuntimeError(f"Unexpected drive3 source: {source}")
    s3 = s3c()
    key = "docs/erasure-test/originals/test.pdf"
    body = pdf("Erasure coding: verified non-empty PDF")
    s3.put_object(
        Bucket=BUCKET, Key=key, Body=body, ContentType="application/pdf",
        Metadata={"owner": "erasure-test", "filename": "test.pdf"},
        Tagging="type=original&visibility=private",
    )
    before = s3.get_object(Bucket=BUCKET, Key=key)["Body"].read()
    assert before == body and len(before) > 0
    before_hash = hashlib.md5(before).hexdigest()
    print(f"Before: {len(before)} bytes, MD5={before_hash}", flush=True)
    command("docker", "stop", "s3-minio")
    try:
        for child in target.iterdir():
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child)
            else:
                child.unlink()
        assert not list(target.iterdir())
        print(f"Cleared only {source} (mounted at /app/drive3)", flush=True)
    finally:
        command("docker", "start", "s3-minio")
    for attempt in range(30):
        try:
            after = s3.get_object(Bucket=BUCKET, Key=key)["Body"].read()
            break
        except Exception:
            if attempt == 29:
                raise
            time.sleep(1)
    assert after == before, "EC did not preserve object contents"
    after_hash = hashlib.md5(after).hexdigest()
    print(f"After:  {len(after)} bytes, MD5={after_hash}", flush=True)
    print("MATCH: complete non-empty PDF restored from remaining shards", flush=True)
    command("mc", "alias", "set", "local", "http://minio:9000", "minioadmin", "minioadmin")
    print(command("mc", "admin", "heal", "--recursive", "--scan", "deep", "local/docvault"), flush=True)
    result = {"bytes_before": len(before), "bytes_after": len(after),
              "md5_before": before_hash, "md5_after": after_hash, "match": after == before}
    Path("/app/results/erasure.json").write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
