from __future__ import annotations

from datetime import datetime, timezone
import json
from urllib.parse import unquote
from xml.sax.saxutils import escape

from localcloud.core.context import RequestContext
from localcloud.core.registry import OperationSpec
from localcloud.gateway.errors import AWSError
from localcloud.persistence.blobs import BlobStore
from localcloud.persistence.database import Database


S3_OPERATIONS = [
    OperationSpec("s3", "ListBuckets", "rest-xml"),
    OperationSpec("s3", "CreateBucket", "rest-xml"),
    OperationSpec("s3", "HeadBucket", "rest-xml"),
    OperationSpec("s3", "DeleteBucket", "rest-xml"),
    OperationSpec("s3", "ListObjectsV2", "rest-xml"),
    OperationSpec("s3", "PutObject", "rest-xml"),
    OperationSpec("s3", "GetObject", "rest-xml"),
    OperationSpec("s3", "HeadObject", "rest-xml"),
    OperationSpec("s3", "DeleteObject", "rest-xml"),
]


class S3Service:
    """Native S3-compatible object storage engine."""

    def __init__(self, db: Database, blobs: BlobStore) -> None:
        self.db = db
        self.blobs = blobs

    def handle(self, ctx: RequestContext) -> tuple[int, dict[str, str], bytes]:
        path = ctx.path.lstrip("/")
        if not path:
            if ctx.method == "GET":
                return self._list_buckets(ctx)
            raise AWSError("MethodNotAllowed", "Unsupported method on service root", 405, "rest-xml")

        parts = path.split("/", 1)
        bucket = unquote(parts[0])
        key = unquote(parts[1]) if len(parts) > 1 and parts[1] != "" else None

        if key is None:
            if ctx.method == "PUT":
                return self._create_bucket(ctx, bucket)
            if ctx.method == "HEAD":
                return self._head_bucket(ctx, bucket)
            if ctx.method == "DELETE":
                return self._delete_bucket(ctx, bucket)
            if ctx.method == "GET":
                return self._list_objects_v2(ctx, bucket)
            raise AWSError("MethodNotAllowed", f"Unsupported bucket method: {ctx.method}", 405, "rest-xml")

        if ctx.method == "PUT":
            return self._put_object(ctx, bucket, key)
        if ctx.method == "GET":
            return self._get_object(ctx, bucket, key)
        if ctx.method == "HEAD":
            return self._head_object(ctx, bucket, key)
        if ctx.method == "DELETE":
            return self._delete_object(ctx, bucket, key)
        raise AWSError("MethodNotAllowed", f"Unsupported object method: {ctx.method}", 405, "rest-xml")

    def _list_buckets(self, ctx: RequestContext) -> tuple[int, dict[str, str], bytes]:
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT name, created_at FROM s3_buckets WHERE account_id = ? ORDER BY name",
                (ctx.account_id,),
            ).fetchall()
        buckets_xml = "".join(
            f"<Bucket><Name>{escape(r['name'])}</Name><CreationDate>{escape(r['created_at'])}</CreationDate></Bucket>"
            for r in rows
        )
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<ListAllMyBucketsResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
            f"<Owner><ID>{escape(ctx.account_id)}</ID><DisplayName>localcloud</DisplayName></Owner>"
            f"<Buckets>{buckets_xml}</Buckets>"
            "</ListAllMyBucketsResult>"
        )
        return 200, {"Content-Type": "application/xml"}, xml.encode("utf-8")

    def _create_bucket(self, ctx: RequestContext, bucket: str) -> tuple[int, dict[str, str], bytes]:
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self.db.transaction() as conn:
            existing = conn.execute(
                "SELECT 1 FROM s3_buckets WHERE account_id = ? AND name = ?",
                (ctx.account_id, bucket),
            ).fetchone()
            if existing:
                raise AWSError("BucketAlreadyOwnedByYou", f"Bucket '{bucket}' already exists", 409, "rest-xml")
            conn.execute(
                "INSERT INTO s3_buckets (account_id, region, name, created_at) VALUES (?, ?, ?, ?)",
                (ctx.account_id, ctx.region, bucket, now),
            )
        return 200, {"Location": f"/{bucket}"}, b""

    def _head_bucket(self, ctx: RequestContext, bucket: str) -> tuple[int, dict[str, str], bytes]:
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT region FROM s3_buckets WHERE account_id = ? AND name = ?",
                (ctx.account_id, bucket),
            ).fetchone()
        if not row:
            raise AWSError("NoSuchBucket", f"The specified bucket '{bucket}' does not exist", 404, "rest-xml")
        return 200, {"x-amz-bucket-region": row["region"]}, b""

    def _delete_bucket(self, ctx: RequestContext, bucket: str) -> tuple[int, dict[str, str], bytes]:
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT 1 FROM s3_buckets WHERE account_id = ? AND name = ?",
                (ctx.account_id, bucket),
            ).fetchone()
            if not row:
                raise AWSError("NoSuchBucket", f"The specified bucket '{bucket}' does not exist", 404, "rest-xml")
            obj = conn.execute(
                "SELECT 1 FROM s3_objects WHERE account_id = ? AND bucket = ? LIMIT 1",
                (ctx.account_id, bucket),
            ).fetchone()
            if obj:
                raise AWSError("BucketNotEmpty", f"The bucket '{bucket}' is not empty", 409, "rest-xml")
            conn.execute(
                "DELETE FROM s3_buckets WHERE account_id = ? AND name = ?",
                (ctx.account_id, bucket),
            )
        return 204, {}, b""

    def _put_object(self, ctx: RequestContext, bucket: str, key: str) -> tuple[int, dict[str, str], bytes]:
        with self.db.transaction() as conn:
            b_row = conn.execute(
                "SELECT 1 FROM s3_buckets WHERE account_id = ? AND name = ?",
                (ctx.account_id, bucket),
            ).fetchone()
            if not b_row:
                raise AWSError("NoSuchBucket", f"The specified bucket '{bucket}' does not exist", 404, "rest-xml")

        blob_path, etag = self.blobs.put(ctx.account_id, bucket, key, ctx.body)
        content_type = ctx.header("Content-Type", "application/octet-stream")
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        meta = {k[11:].lower(): v for k, v in ctx.headers.items() if k.lower().startswith("x-amz-meta-")}

        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO s3_objects (account_id, bucket, key, etag, size, content_type, metadata_json, blob_path, last_modified)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(account_id, bucket, key) DO UPDATE SET
                    etag=excluded.etag,
                    size=excluded.size,
                    content_type=excluded.content_type,
                    metadata_json=excluded.metadata_json,
                    blob_path=excluded.blob_path,
                    last_modified=excluded.last_modified
                """,
                (ctx.account_id, bucket, key, etag, len(ctx.body), content_type, json.dumps(meta), blob_path, now),
            )
        return 200, {"ETag": f'"{etag}"'}, b""

    def _get_object(self, ctx: RequestContext, bucket: str, key: str) -> tuple[int, dict[str, str], bytes]:
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT etag, size, content_type, metadata_json, blob_path, last_modified FROM s3_objects WHERE account_id = ? AND bucket = ? AND key = ?",
                (ctx.account_id, bucket, key),
            ).fetchone()
        if not row:
            raise AWSError("NoSuchKey", f"The specified key '{key}' does not exist", 404, "rest-xml")
        data = self.blobs.get(row["blob_path"])
        headers = {
            "Content-Type": row["content_type"],
            "ETag": f'"{row["etag"]}"',
            "Last-Modified": row["last_modified"],
        }
        for mk, mv in json.loads(row["metadata_json"]).items():
            headers[f"x-amz-meta-{mk}"] = mv
        return 200, headers, data

    def _head_object(self, ctx: RequestContext, bucket: str, key: str) -> tuple[int, dict[str, str], bytes]:
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT etag, size, content_type, last_modified FROM s3_objects WHERE account_id = ? AND bucket = ? AND key = ?",
                (ctx.account_id, bucket, key),
            ).fetchone()
        if not row:
            raise AWSError("NoSuchKey", f"The specified key '{key}' does not exist", 404, "rest-xml")
        return 200, {
            "Content-Type": row["content_type"],
            "ETag": f'"{row["etag"]}"',
            "Content-Length": str(row["size"]),
            "Last-Modified": row["last_modified"],
        }, b""

    def _delete_object(self, ctx: RequestContext, bucket: str, key: str) -> tuple[int, dict[str, str], bytes]:
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT blob_path FROM s3_objects WHERE account_id = ? AND bucket = ? AND key = ?",
                (ctx.account_id, bucket, key),
            ).fetchone()
            if row:
                self.blobs.delete(row["blob_path"])
                conn.execute(
                    "DELETE FROM s3_objects WHERE account_id = ? AND bucket = ? AND key = ?",
                    (ctx.account_id, bucket, key),
                )
        return 204, {}, b""

    def _list_objects_v2(self, ctx: RequestContext, bucket: str) -> tuple[int, dict[str, str], bytes]:
        prefix = (ctx.query_params.get("prefix") or [""])[0]
        max_keys = int((ctx.query_params.get("max-keys") or ["1000"])[0])
        with self.db.transaction() as conn:
            b_row = conn.execute(
                "SELECT 1 FROM s3_buckets WHERE account_id = ? AND name = ?",
                (ctx.account_id, bucket),
            ).fetchone()
            if not b_row:
                raise AWSError("NoSuchBucket", f"The specified bucket '{bucket}' does not exist", 404, "rest-xml")
            rows = conn.execute(
                "SELECT key, etag, size, last_modified FROM s3_objects WHERE account_id = ? AND bucket = ? AND key LIKE ? ORDER BY key LIMIT ?",
                (ctx.account_id, bucket, f"{prefix}%", max_keys),
            ).fetchall()

        contents = "".join(
            f"<Contents><Key>{escape(r['key'])}</Key>"
            f"<LastModified>{escape(r['last_modified'])}</LastModified>"
            f"<ETag>\"{escape(r['etag'])}\"</ETag>"
            f"<Size>{r['size']}</Size>"
            "<StorageClass>STANDARD</StorageClass></Contents>"
            for r in rows
        )
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
            f"<Name>{escape(bucket)}</Name>"
            f"<Prefix>{escape(prefix)}</Prefix>"
            f"<KeyCount>{len(rows)}</KeyCount>"
            f"<MaxKeys>{max_keys}</MaxKeys>"
            "<IsTruncated>false</IsTruncated>"
            f"{contents}"
            "</ListBucketResult>"
        )
        return 200, {"Content-Type": "application/xml"}, xml.encode("utf-8")

