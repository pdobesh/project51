"""FakeAws with the extra S3, STS and Glue calls that the upload and the clean-up tools make, and a check of every
call against the service models of botocore."""

from __future__ import annotations

import base64
import hashlib
import io

import pytest

from tests.fake_aws import REGION, FakeAws, FakeError

ACCOUNT = "111122223333"
OWNER = f"arn:aws:iam::{ACCOUNT}:user/owner"


def bucket_name(name: str) -> str:
    return f"rl-data-{name}-{ACCOUNT}-{REGION}"


class Body(io.BytesIO):
    def iter_chunks(self):
        yield self.read()


class FakeLake(FakeAws):
    """The three buckets of 11-lake, the database rl_raw and its table events."""

    def __init__(self, arn: str = OWNER, sources: str = "drills_b03,drills_b04"):
        super().__init__(ACCOUNT)
        self.arn = arn
        for name in ("raw", "lake", "athena-results"):
            self.add_bucket(bucket_name(name), {"Repo": "project51", "ManagedBy": "11-lake"})
        self.add_database("rl_raw")
        self.databases["rl_raw"]["tables"]["events"] = {
            "location": f"s3://{bucket_name('raw')}/incoming/",
            "properties": {"projection.source.values": sources, "projection.dt.range": "2026-10-01,NOW+1DAYS"},
        }

    def keys(self, name: str) -> list[str]:
        return [item["Key"] for item in self.buckets[bucket_name(name)]["versions"]]

    def _sts_GetCallerIdentity(self):
        return {"Account": self.account, "Arn": self.arn}

    def _find(self, bucket: str, owner: str | None, key: str) -> dict:
        found = [item for item in self._bucket(bucket, owner)["versions"] if item["Key"] == key]
        if not found or found[-1]["marker"]:
            raise FakeError("404", "Not Found")
        return found[-1]

    def _s3_HeadObject(self, Bucket, Key, ChecksumMode, ExpectedBucketOwner=None):
        assert ChecksumMode == "ENABLED"
        item = self._find(Bucket, ExpectedBucketOwner, Key)
        answer = {"ContentLength": len(item["Body"])}
        if item.get("checksum"):
            answer["ChecksumSHA256"] = item["checksum"]
        return answer

    def _s3_GetObject(self, Bucket, Key, ExpectedBucketOwner=None):
        return {"Body": Body(self._find(Bucket, ExpectedBucketOwner, Key)["Body"])}

    def _s3_PutObject(self, Bucket, Key, Body, ChecksumSHA256=None, **rest):
        if ChecksumSHA256:
            assert ChecksumSHA256 == base64.b64encode(hashlib.sha256(Body).digest()).decode("ascii")
        super()._s3_PutObject(Bucket, Key, Body, **rest)
        self.buckets[Bucket]["versions"][-1]["checksum"] = ChecksumSHA256

    def _s3_ListObjectVersions(self, Bucket, ExpectedBucketOwner=None, KeyMarker=None, VersionIdMarker=None, Prefix=""):
        versions = [item for item in self._bucket(Bucket, ExpectedBucketOwner)["versions"]
                    if item["Key"].startswith(Prefix)]
        start = 0
        if KeyMarker is not None:
            start = 1 + [(item["Key"], item["VersionId"]) for item in versions].index((KeyMarker, VersionIdMarker))
        page = versions[start:start + self.page]
        answer = {"IsTruncated": len(versions) > start + self.page}
        if answer["IsTruncated"]:
            answer |= {"NextKeyMarker": page[-1]["Key"], "NextVersionIdMarker": page[-1]["VersionId"]}
        for item in page:
            kind = "DeleteMarkers" if item["marker"] else "Versions"
            answer.setdefault(kind, []).append({"Key": item["Key"], "VersionId": item["VersionId"]})
        return answer

    def _s3_ListMultipartUploads(self, Bucket, ExpectedBucketOwner=None, Prefix=""):
        found = super()._s3_ListMultipartUploads(Bucket, ExpectedBucketOwner).get("Uploads", [])
        return {"Uploads": [upload for upload in found if upload["Key"].startswith(Prefix)]}

    def _glue_GetDatabases(self):
        return {"DatabaseList": [{"Name": name} for name in self.databases]}

    def _glue_GetTables(self, DatabaseName):
        return {"TableList": [{"Name": name, "StorageDescriptor": {"Location": table["location"]}}
                              for name, table in self._database(DatabaseName)["tables"].items()]}


def assert_calls_exist(calls) -> None:
    """Every (service, Operation, parameters) is valid for botocore. Reads the packaged models, opens no session."""
    pytest.importorskip("botocore")  # not in the required check
    from botocore.loaders import Loader
    from botocore.model import ServiceModel
    from botocore.validate import ParamValidator

    loader = Loader([Loader.BUILTIN_DATA_PATH], include_default_search_paths=False)
    models = {}
    for service, operation, parameters in calls:
        if service not in models:
            models[service] = ServiceModel(loader.load_service_model(service, "service-2"), service)
        shape = models[service].operation_model(operation).input_shape
        if shape is None:
            assert not parameters, operation
        else:
            report = ParamValidator().validate(parameters, shape)
            assert not report.has_errors(), f"{service} {operation}: {report.generate_report()}"
