"""Run unchanged supplied checks for criteria 1-9, with version restore before structure.

Lifecycle is checked against the real SDK schema in check_extra.py instead.
No select scenario is executed: criterion 10 is excluded by the user.
"""

import subprocess
import sys

from botocore.exceptions import ClientError

from check import BUCKET, s3c
from setup_storage import CONTRACT


def main():
    s3 = s3c()
    try:
        s3.head_object(Bucket=BUCKET, Key=CONTRACT)
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "404":
            raise
    else:
        # Возвращаем предусловие versioning при повторной проверке, только для фикстуры.
        s3.delete_object(Bucket=BUCKET, Key=CONTRACT)
    result = subprocess.run([
        sys.executable, "check.py", "infrastructure", "versioning", "structure",
        "multipart", "access", "events", "resilience", "api",
    ])
    sys.exit(result.returncode)


if __name__ == "__main__":
    main()
