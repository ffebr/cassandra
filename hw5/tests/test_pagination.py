"""Regression: S3 inventories must not stop at the first page."""

import unittest

from botocore.stub import Stubber

from api import main


class PaginationTest(unittest.TestCase):
    def test_inventory_reads_continuation_token_and_empty_pages(self):
        prefix = "docs/alice/originals/"
        with Stubber(main.s3) as stub:
            stub.add_response("list_objects_v2", {
                "IsTruncated": True, "NextContinuationToken": "second-page",
                "Contents": [{"Key": prefix + "one.pdf", "Size": 1}],
            }, {"Bucket": main.BUCKET, "Prefix": prefix})
            # Пустая промежуточная страница не должна завершить обход.
            stub.add_response("list_objects_v2", {
                "IsTruncated": True, "NextContinuationToken": "third-page",
            }, {"Bucket": main.BUCKET, "Prefix": prefix, "ContinuationToken": "second-page"})
            stub.add_response("list_objects_v2", {
                "IsTruncated": False,
                "Contents": [{"Key": prefix + "two.pdf", "Size": 2}],
            }, {"Bucket": main.BUCKET, "Prefix": prefix, "ContinuationToken": "third-page"})
            self.assertEqual(list(main.objects(prefix)), [
                {"Key": prefix + "one.pdf", "Size": 1},
                {"Key": prefix + "two.pdf", "Size": 2},
            ])
            stub.assert_no_pending_responses()


if __name__ == "__main__":
    unittest.main()
