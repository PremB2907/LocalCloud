from __future__ import annotations

import json
import secrets
import time

from localcloud.core.context import RequestContext
from localcloud.core.registry import OperationSpec
from localcloud.gateway.errors import AWSError
from localcloud.persistence.database import Database


APIGATEWAYV2_OPERATIONS = [
    OperationSpec("apigatewayv2", "CreateApi", "rest-json"),
    OperationSpec("apigatewayv2", "GetApi", "rest-json"),
    OperationSpec("apigatewayv2", "GetApis", "rest-json"),
    OperationSpec("apigatewayv2", "DeleteApi", "rest-json"),
    OperationSpec("apigatewayv2", "CreateRoute", "rest-json"),
    OperationSpec("apigatewayv2", "GetRoutes", "rest-json"),
    OperationSpec("apigatewayv2", "CreateIntegration", "rest-json"),
    OperationSpec("apigatewayv2", "GetIntegrations", "rest-json"),
    OperationSpec("apigatewayv2", "CreateStage", "rest-json"),
    OperationSpec("apigatewayv2", "GetStages", "rest-json"),
    OperationSpec("apigatewayv2", "DeleteStage", "rest-json"),
]


class APIGatewayV2Service:
    """Native API Gateway v2 (HTTP/WebSocket API) service."""

    def __init__(self, db: Database, lambda_svc=None) -> None:
        self.db = db
        self.lambda_svc = lambda_svc
        with self.db.transaction() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS apigwv2_apis (
                    api_id TEXT PRIMARY KEY,
                    account_id TEXT NOT NULL,
                    region TEXT NOT NULL,
                    name TEXT NOT NULL,
                    protocol_type TEXT NOT NULL DEFAULT 'HTTP',
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS apigwv2_routes (
                    route_id TEXT PRIMARY KEY,
                    api_id TEXT NOT NULL,
                    route_key TEXT NOT NULL,
                    target TEXT DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS apigwv2_integrations (
                    integration_id TEXT PRIMARY KEY,
                    api_id TEXT NOT NULL,
                    integration_type TEXT NOT NULL,
                    integration_uri TEXT DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS apigwv2_stages (
                    api_id TEXT NOT NULL,
                    stage_name TEXT NOT NULL,
                    auto_deploy INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY (api_id, stage_name)
                );
                """
            )

    def handle(self, ctx: RequestContext) -> tuple[int, dict[str, str], bytes]:
        parts = [p for p in ctx.path.split("/") if p]
        # /execute-api/{apiId}/{stage}/{path...}
        if len(parts) >= 3 and parts[0] == "execute-api":
            return self._invoke_http(ctx, parts[1], "/" + "/".join(parts[3:]))

        # /v2/apis
        if parts == ["v2", "apis"]:
            if ctx.method == "POST":
                return self._create_api(ctx)
            if ctx.method == "GET":
                return self._get_apis(ctx)

        # /v2/apis/{apiId}
        if len(parts) == 3 and parts[:2] == ["v2", "apis"]:
            if ctx.method == "GET":
                return self._get_api(ctx, parts[2])
            if ctx.method == "DELETE":
                return self._delete_api(ctx, parts[2])

        # /v2/apis/{apiId}/routes
        if len(parts) == 4 and parts[:2] == ["v2", "apis"] and parts[3] == "routes":
            if ctx.method == "POST":
                return self._create_route(ctx, parts[2])
            if ctx.method == "GET":
                return self._get_routes(ctx, parts[2])

        # /v2/apis/{apiId}/integrations
        if len(parts) == 4 and parts[:2] == ["v2", "apis"] and parts[3] == "integrations":
            if ctx.method == "POST":
                return self._create_integration(ctx, parts[2])
            if ctx.method == "GET":
                return self._get_integrations(ctx, parts[2])

        # /v2/apis/{apiId}/stages
        if len(parts) == 4 and parts[:2] == ["v2", "apis"] and parts[3] == "stages":
            if ctx.method == "POST":
                return self._create_stage(ctx, parts[2])
            if ctx.method == "GET":
                return self._get_stages(ctx, parts[2])

        if len(parts) == 5 and parts[:2] == ["v2", "apis"] and parts[3] == "stages" and ctx.method == "DELETE":
            return self._delete_stage(ctx, parts[2], parts[4])

        raise AWSError("NotFoundException", f"Unsupported API Gateway v2 path: {ctx.method} {ctx.path}", 404, "rest-json")

    def _create_api(self, ctx: RequestContext) -> tuple[int, dict[str, str], bytes]:
        payload = json.loads(ctx.body.decode("utf-8") or "{}")
        api_id = secrets.token_hex(5)
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        name = payload.get("Name") or payload.get("name", "api")
        proto = payload.get("ProtocolType") or payload.get("protocolType", "HTTP")
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT INTO apigwv2_apis (api_id, account_id, region, name, protocol_type, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (api_id, ctx.account_id, ctx.region, name, proto, now),
            )
        return 201, {"Content-Type": "application/json"}, json.dumps(
            {
                "apiId": api_id,
                "name": name,
                "protocolType": proto,
                "createdDate": now,
                "apiEndpoint": f"http://127.0.0.1:4566/{api_id}",
            }
        ).encode("utf-8")

    def _get_apis(self, ctx: RequestContext) -> tuple[int, dict[str, str], bytes]:
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT api_id, name, protocol_type, created_at FROM apigwv2_apis WHERE account_id=? AND region=?",
                (ctx.account_id, ctx.region),
            ).fetchall()
        return 200, {"Content-Type": "application/json"}, json.dumps(
            {
                "items": [
                    {
                        "apiId": r["api_id"],
                        "name": r["name"],
                        "protocolType": r["protocol_type"],
                        "createdDate": r["created_at"],
                    }
                    for r in rows
                ]
            }
        ).encode("utf-8")

    def _get_api(self, ctx: RequestContext, api_id: str) -> tuple[int, dict[str, str], bytes]:
        with self.db.transaction() as conn:
            r = conn.execute(
                "SELECT api_id, name, protocol_type, created_at FROM apigwv2_apis WHERE api_id=? AND account_id=?",
                (api_id, ctx.account_id),
            ).fetchone()
        if not r:
            raise AWSError("NotFoundException", f"API {api_id} not found", 404, "rest-json")
        return 200, {"Content-Type": "application/json"}, json.dumps(
            {"ApiId": r["api_id"], "Name": r["name"], "ProtocolType": r["protocol_type"], "CreatedDate": r["created_at"]}
        ).encode("utf-8")

    def _delete_api(self, ctx: RequestContext, api_id: str) -> tuple[int, dict[str, str], bytes]:
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM apigwv2_apis WHERE api_id=? AND account_id=?", (api_id, ctx.account_id))
        return 204, {}, b""

    def _create_route(self, ctx: RequestContext, api_id: str) -> tuple[int, dict[str, str], bytes]:
        payload = json.loads(ctx.body.decode("utf-8") or "{}")
        rid = secrets.token_hex(5)
        rkey = payload.get("RouteKey") or payload.get("routeKey", "$default")
        target = payload.get("Target") or payload.get("target", "")
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT INTO apigwv2_routes (route_id, api_id, route_key, target) VALUES (?, ?, ?, ?)",
                (rid, api_id, rkey, target),
            )
        return 201, {"Content-Type": "application/json"}, json.dumps(
            {"routeId": rid, "routeKey": rkey, "target": target}
        ).encode("utf-8")

    def _get_routes(self, ctx: RequestContext, api_id: str) -> tuple[int, dict[str, str], bytes]:
        with self.db.transaction() as conn:
            rows = conn.execute("SELECT route_id, route_key, target FROM apigwv2_routes WHERE api_id=?", (api_id,)).fetchall()
        return 200, {"Content-Type": "application/json"}, json.dumps(
            {"items": [{"routeId": r["route_id"], "routeKey": r["route_key"], "target": r["target"]} for r in rows]}
        ).encode("utf-8")

    def _create_integration(self, ctx: RequestContext, api_id: str) -> tuple[int, dict[str, str], bytes]:
        payload = json.loads(ctx.body.decode("utf-8") or "{}")
        iid = secrets.token_hex(5)
        itype = payload.get("IntegrationType") or payload.get("integrationType", "AWS_PROXY")
        iuri = payload.get("IntegrationUri") or payload.get("integrationUri", "")
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT INTO apigwv2_integrations (integration_id, api_id, integration_type, integration_uri) VALUES (?, ?, ?, ?)",
                (iid, api_id, itype, iuri),
            )
        return 201, {"Content-Type": "application/json"}, json.dumps(
            {"integrationId": iid, "integrationType": itype, "integrationUri": iuri}
        ).encode("utf-8")

    def _get_integrations(self, ctx: RequestContext, api_id: str) -> tuple[int, dict[str, str], bytes]:
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT integration_id, integration_type, integration_uri FROM apigwv2_integrations WHERE api_id=?",
                (api_id,),
            ).fetchall()
        return 200, {"Content-Type": "application/json"}, json.dumps(
            {"items": [{"integrationId": r["integration_id"], "integrationType": r["integration_type"], "integrationUri": r["integration_uri"]} for r in rows]}
        ).encode("utf-8")

    def _create_stage(self, ctx: RequestContext, api_id: str) -> tuple[int, dict[str, str], bytes]:
        payload = json.loads(ctx.body.decode("utf-8") or "{}")
        sname = payload.get("StageName") or payload.get("stageName", "$default")
        auto = payload.get("AutoDeploy", payload.get("autoDeploy", True))
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO apigwv2_stages (api_id, stage_name, auto_deploy) VALUES (?, ?, ?)",
                (api_id, sname, 1 if auto else 0),
            )
        return 201, {"Content-Type": "application/json"}, json.dumps({"stageName": sname, "autoDeploy": bool(auto)}).encode("utf-8")

    def _get_stages(self, ctx: RequestContext, api_id: str) -> tuple[int, dict[str, str], bytes]:
        with self.db.transaction() as conn:
            rows = conn.execute("SELECT stage_name, auto_deploy FROM apigwv2_stages WHERE api_id=?", (api_id,)).fetchall()
        return 200, {"Content-Type": "application/json"}, json.dumps(
            {"items": [{"stageName": r["stage_name"], "autoDeploy": bool(r["auto_deploy"])} for r in rows]}
        ).encode("utf-8")

    def _delete_stage(self, ctx: RequestContext, api_id: str, stage_name: str) -> tuple[int, dict[str, str], bytes]:
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM apigwv2_stages WHERE api_id=? AND stage_name=?", (api_id, stage_name))
        return 204, {}, b""

    def _invoke_http(self, ctx: RequestContext, api_id: str, req_path: str) -> tuple[int, dict[str, str], bytes]:
        route_key = f"{ctx.method.upper()} {req_path}"
        with self.db.transaction() as conn:
            r = conn.execute(
                "SELECT target FROM apigwv2_routes WHERE api_id=? AND (route_key=? OR route_key='$default') LIMIT 1",
                (api_id, route_key),
            ).fetchone()
            if not r or not r["target"]:
                raise AWSError("NotFoundException", f"Route not found: {route_key}", 404, "rest-json")
            iid = r["target"].split("/")[-1]
            integ = conn.execute(
                "SELECT integration_uri FROM apigwv2_integrations WHERE api_id=? AND integration_id=?",
                (api_id, iid),
            ).fetchone()
        if not integ or not self.lambda_svc:
            raise AWSError("NotFoundException", f"Integration not found for {route_key}", 404, "rest-json")
        uri = integ["integration_uri"]
        if ":function:" in uri:
            fn_name = uri.split(":function:")[-1].split("/")[0]
            event = {
                "version": "2.0",
                "routeKey": route_key,
                "rawPath": req_path,
                "requestContext": {"http": {"method": ctx.method.upper(), "path": req_path}},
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
        raise AWSError("BadRequestException", "Unsupported integration URI", 400, "rest-json")
