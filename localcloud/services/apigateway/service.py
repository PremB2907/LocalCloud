from __future__ import annotations

import json
import secrets
import time

from localcloud.core.context import RequestContext
from localcloud.core.registry import OperationSpec
from localcloud.gateway.errors import AWSError
from localcloud.persistence.database import Database
from localcloud.services.lambda_service.service import LambdaService


APIGATEWAY_OPERATIONS = [
    OperationSpec("apigateway", "CreateRestApi", "rest-json"),
    OperationSpec("apigateway", "GetRestApi", "rest-json"),
    OperationSpec("apigateway", "GetRestApis", "rest-json"),
    OperationSpec("apigateway", "DeleteRestApi", "rest-json"),
    OperationSpec("apigateway", "GetResources", "rest-json"),
    OperationSpec("apigateway", "CreateResource", "rest-json"),
    OperationSpec("apigateway", "PutMethod", "rest-json"),
    OperationSpec("apigateway", "PutIntegration", "rest-json"),
    OperationSpec("apigateway", "CreateDeployment", "rest-json"),
]


class APIGatewayService:
    """Native API Gateway REST API management and local Lambda invocation."""

    def __init__(self, db: Database, lambda_svc: LambdaService) -> None:
        self.db = db
        self.lambda_svc = lambda_svc
        with self.db.transaction() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS apigw_apis (
                    id TEXT PRIMARY KEY,
                    account_id TEXT NOT NULL,
                    region TEXT NOT NULL,
                    name TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS apigw_resources (
                    id TEXT PRIMARY KEY,
                    api_id TEXT NOT NULL,
                    parent_id TEXT,
                    path_part TEXT NOT NULL,
                    path TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS apigw_integrations (
                    api_id TEXT NOT NULL,
                    resource_id TEXT NOT NULL,
                    http_method TEXT NOT NULL,
                    uri TEXT NOT NULL,
                    PRIMARY KEY (api_id, resource_id, http_method)
                );
                """
            )

    def handle(self, ctx: RequestContext) -> tuple[int, dict[str, str], bytes]:
        parts = [p for p in ctx.path.split("/") if p]
        # Local invocation: /restapis/{api_id}/{stage}/_user_request_/{path...}
        if len(parts) >= 4 and parts[0] == "restapis" and parts[3] == "_user_request_":
            return self._invoke_stage(ctx, parts[1], "/" + "/".join(parts[4:]))

        if parts == ["restapis"]:
            if ctx.method == "POST":
                return self._create_rest_api(ctx)
            if ctx.method == "GET":
                return self._get_rest_apis(ctx)

        if len(parts) == 2 and parts[0] == "restapis":
            if ctx.method == "GET":
                return self._get_rest_api(ctx, parts[1])
            if ctx.method == "DELETE":
                return self._delete_rest_api(ctx, parts[1])

        if len(parts) == 3 and parts[0] == "restapis" and parts[2] == "resources":
            if ctx.method == "GET":
                return self._get_resources(ctx, parts[1])

        if len(parts) == 4 and parts[0] == "restapis" and parts[2] == "resources" and ctx.method == "POST":
            return self._create_resource(ctx, parts[1], parts[3])

        if len(parts) == 6 and parts[0] == "restapis" and parts[2] == "resources" and parts[4] == "methods" and ctx.method == "PUT":
            return 201, {"Content-Type": "application/json"}, json.dumps({"httpMethod": parts[5]}).encode("utf-8")

        if len(parts) == 7 and parts[0] == "restapis" and parts[2] == "resources" and parts[4] == "methods" and parts[6] == "integration" and ctx.method == "PUT":
            return self._put_integration(ctx, parts[1], parts[3], parts[5])

        if len(parts) == 3 and parts[0] == "restapis" and parts[2] == "deployments" and ctx.method == "POST":
            return 201, {"Content-Type": "application/json"}, json.dumps({"id": secrets.token_hex(5)}).encode("utf-8")

        raise AWSError("NotFoundException", f"Unsupported API Gateway path: {ctx.method} {ctx.path}", 404, "rest-json")

    def _create_rest_api(self, ctx: RequestContext) -> tuple[int, dict[str, str], bytes]:
        payload = json.loads(ctx.body.decode("utf-8") or "{}")
        api_id = secrets.token_hex(5)
        root_id = secrets.token_hex(5)
        now = time.time()
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT INTO apigw_apis (id, account_id, region, name, created_at) VALUES (?, ?, ?, ?, ?)",
                (api_id, ctx.account_id, ctx.region, payload["name"], now),
            )
            conn.execute(
                "INSERT INTO apigw_resources (id, api_id, parent_id, path_part, path) VALUES (?, ?, NULL, '', '/')",
                (root_id, api_id),
            )
        return 201, {"Content-Type": "application/json"}, json.dumps(
            {"id": api_id, "name": payload["name"], "createdDate": now, "rootResourceId": root_id}
        ).encode("utf-8")

    def _get_rest_apis(self, ctx: RequestContext) -> tuple[int, dict[str, str], bytes]:
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT id, name, created_at FROM apigw_apis WHERE account_id=? AND region=?",
                (ctx.account_id, ctx.region),
            ).fetchall()
        return 200, {"Content-Type": "application/json"}, json.dumps(
            {"item": [{"id": r["id"], "name": r["name"], "createdDate": r["created_at"]} for r in rows]}
        ).encode("utf-8")

    def _get_rest_api(self, ctx: RequestContext, api_id: str) -> tuple[int, dict[str, str], bytes]:
        with self.db.transaction() as conn:
            r = conn.execute("SELECT id, name, created_at FROM apigw_apis WHERE id=? AND account_id=?", (api_id, ctx.account_id)).fetchone()
        if not r:
            raise AWSError("NotFoundException", f"API {api_id} not found", 404, "rest-json")
        return 200, {"Content-Type": "application/json"}, json.dumps({"id": r["id"], "name": r["name"], "createdDate": r["created_at"]}).encode("utf-8")

    def _delete_rest_api(self, ctx: RequestContext, api_id: str) -> tuple[int, dict[str, str], bytes]:
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM apigw_apis WHERE id=? AND account_id=?", (api_id, ctx.account_id))
        return 202, {}, b""

    def _get_resources(self, ctx: RequestContext, api_id: str) -> tuple[int, dict[str, str], bytes]:
        with self.db.transaction() as conn:
            rows = conn.execute("SELECT id, parent_id, path_part, path FROM apigw_resources WHERE api_id=?", (api_id,)).fetchall()
        return 200, {"Content-Type": "application/json"}, json.dumps(
            {"item": [{"id": r["id"], "parentId": r["parent_id"], "pathPart": r["path_part"], "path": r["path"]} for r in rows]}
        ).encode("utf-8")

    def _create_resource(self, ctx: RequestContext, api_id: str, parent_id: str) -> tuple[int, dict[str, str], bytes]:
        payload = json.loads(ctx.body.decode("utf-8") or "{}")
        part = payload["pathPart"]
        rid = secrets.token_hex(5)
        with self.db.transaction() as conn:
            parent = conn.execute("SELECT path FROM apigw_resources WHERE id=? AND api_id=?", (parent_id, api_id)).fetchone()
            if not parent:
                raise AWSError("NotFoundException", f"Parent resource {parent_id} not found", 404, "rest-json")
            full_path = "/" + part if parent["path"] == "/" else f"{parent['path']}/{part}"
            conn.execute(
                "INSERT INTO apigw_resources (id, api_id, parent_id, path_part, path) VALUES (?, ?, ?, ?, ?)",
                (rid, api_id, parent_id, part, full_path),
            )
        return 201, {"Content-Type": "application/json"}, json.dumps(
            {"id": rid, "parentId": parent_id, "pathPart": part, "path": full_path}
        ).encode("utf-8")

    def _put_integration(self, ctx: RequestContext, api_id: str, res_id: str, method: str) -> tuple[int, dict[str, str], bytes]:
        payload = json.loads(ctx.body.decode("utf-8") or "{}")
        uri = payload.get("uri", "")
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO apigw_integrations (api_id, resource_id, http_method, uri)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(api_id, resource_id, http_method) DO UPDATE SET uri=excluded.uri
                """,
                (api_id, res_id, method.upper(), uri),
            )
        return 201, {"Content-Type": "application/json"}, json.dumps({"uri": uri, "type": payload.get("type", "AWS_PROXY")}).encode("utf-8")

    def _invoke_stage(self, ctx: RequestContext, api_id: str, req_path: str) -> tuple[int, dict[str, str], bytes]:
        with self.db.transaction() as conn:
            res = conn.execute("SELECT id FROM apigw_resources WHERE api_id=? AND path=?", (api_id, req_path)).fetchone()
            if not res:
                raise AWSError("NotFoundException", f"Route not found: {req_path}", 404, "rest-json")
            integ = conn.execute(
                "SELECT uri FROM apigw_integrations WHERE api_id=? AND resource_id=? AND (http_method=? OR http_method='ANY')",
                (api_id, res["id"], ctx.method.upper()),
            ).fetchone()
        if not integ:
            raise AWSError("NotFoundException", f"No integration for {ctx.method} {req_path}", 404, "rest-json")

        uri = integ["uri"]
        if ":function:" in uri:
            fn_name = uri.split(":function:")[-1].split("/")[0]
            event = {
                "httpMethod": ctx.method,
                "path": req_path,
                "body": ctx.body.decode("utf-8", errors="replace"),
                "queryStringParameters": {k: v[0] for k, v in ctx.query_params.items()},
            }
            _, _, out = self.lambda_svc.invoke_local(
                ctx.account_id,
                ctx.region,
                fn_name,
                json.dumps(event).encode("utf-8"),
                caller_principal="apigateway.amazonaws.com",
                source_arn=f"arn:aws:execute-api:{ctx.region}:{ctx.account_id}:{api_id}/*/{ctx.method.upper()}{req_path}",
                source_account=ctx.account_id,
            )
            data = json.loads(out.decode("utf-8"))
            if isinstance(data, dict) and "statusCode" in data:
                return int(data["statusCode"]), data.get("headers", {"Content-Type": "application/json"}), str(data.get("body", "")).encode("utf-8")
            return 200, {"Content-Type": "application/json"}, out
        raise AWSError("BadRequestException", "Only Lambda integrations are currently supported", 400, "rest-json")

