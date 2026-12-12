from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
from urllib.parse import parse_qs, urlsplit

from localcloud import __version__
from localcloud.core.context import RequestContext
from localcloud.core.registry import ServiceRegistry
from localcloud.gateway.errors import AWSError
from localcloud.gateway.router import identify_request


class LocalCloudGateway:
    """Native LocalCloud AWS-compatible HTTP Edge Gateway."""

    def __init__(
        self,
        registry: ServiceRegistry,
        host: str = "127.0.0.1",
        port: int = 4566,
        auth_mode: str = "permissive",
        iam_service=None,
        sts_service=None,
    ) -> None:
        if auth_mode not in {"permissive", "strict"}:
            raise ValueError(f"Unknown auth_mode: {auth_mode}")
        if auth_mode == "strict" and iam_service is None:
            raise ValueError("strict auth_mode requires iam_service")
        self.registry = registry
        self.host = host
        self.port = port
        self.auth_mode = auth_mode
        self.iam_service = iam_service
        self.sts_service = sts_service
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def start(self, background: bool = True) -> int:
        gateway = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args) -> None:  # noqa: A002
                return

            def _handle_all(self) -> None:
                parsed = urlsplit(self.path)
                content_length = int(self.headers.get("Content-Length", "0") or "0")
                body = self.rfile.read(content_length) if content_length > 0 else b""

                if parsed.path == "/_localcloud/health":
                    payload = json.dumps(
                        {
                            "status": "ok",
                            "engine": "localcloud-native",
                            "version": __version__,
                            "services": gateway.registry.list_services(),
                        }
                    ).encode("utf-8")
                    self._send(200, {"Content-Type": "application/json"}, payload)
                    return

                if parsed.path == "/_localcloud/compatibility":
                    payload = json.dumps(gateway.registry.compatibility_report()).encode("utf-8")
                    self._send(200, {"Content-Type": "application/json"}, payload)
                    return

                ctx = RequestContext(
                    method=self.command,
                    path=parsed.path,
                    headers={k: v for k, v in self.headers.items()},
                    query_params=parse_qs(parsed.query, keep_blank_values=True),
                    body=body,
                )
                identify_request(ctx, allow_account_override=(gateway.auth_mode == "permissive"))

                if gateway.auth_mode == "strict":
                    import hmac
                    import json as _json
                    import time as _time
                    from localcloud.auth.iam_eval import evaluate_policies
                    from localcloud.auth.sigv4 import verify_sigv4

                    def _lookup_secret(ak_id: str) -> str | None:
                        sec = gateway.iam_service.lookup_secret(ak_id)
                        if sec:
                            return sec
                        if gateway.sts_service is not None:
                            sess = gateway.sts_service.lookup_session(ak_id)
                            if sess:
                                return sess["secret_access_key"]
                        return None

                    ok, msg = verify_sigv4(ctx, _lookup_secret)
                    if not ok:
                        err = AWSError("SignatureDoesNotMatch", msg, status_code=403, protocol=ctx.protocol or "rest-json")
                        status, hdrs, err_body = err.to_response(ctx.request_id)
                        hdrs["x-amzn-requestid"] = ctx.request_id
                        self._send(status, hdrs, err_body)
                        return

                    ak = ctx.extra.get("access_key_id", "")
                    principal = gateway.iam_service.resolve_principal(ak)
                    if principal:
                        acct_id, user_name = principal
                        ctx.account_id = acct_id
                        ctx.extra["principal_arn"] = f"arn:aws:iam::{acct_id}:user/{user_name}" if user_name != "root" else f"arn:aws:iam::{acct_id}:root"
                        if user_name != "root":
                            policies = gateway.iam_service.get_user_policies(acct_id, user_name)
                            action = f"{ctx.service}:{ctx.operation or '*'}"
                            allowed, reason = evaluate_policies(policies, action, "*")
                            if not allowed:
                                err = AWSError("AccessDenied", reason, status_code=403, protocol=ctx.protocol or "rest-json")
                                status, hdrs, err_body = err.to_response(ctx.request_id)
                                hdrs["x-amzn-requestid"] = ctx.request_id
                                self._send(status, hdrs, err_body)
                                return
                    elif gateway.sts_service is not None:
                        sess = gateway.sts_service.lookup_session(ak)
                        if not sess:
                            err = AWSError("InvalidClientTokenId", "Unknown principal", status_code=403, protocol=ctx.protocol or "rest-json")
                            status, hdrs, err_body = err.to_response(ctx.request_id)
                            hdrs["x-amzn-requestid"] = ctx.request_id
                            self._send(status, hdrs, err_body)
                            return
                        tok = ctx.header("x-amz-security-token")
                        if not tok or not hmac.compare_digest(tok, sess["session_token"]):
                            err = AWSError("InvalidClientTokenId", "Invalid session token", status_code=403, protocol=ctx.protocol or "rest-json")
                            status, hdrs, err_body = err.to_response(ctx.request_id)
                            hdrs["x-amzn-requestid"] = ctx.request_id
                            self._send(status, hdrs, err_body)
                            return
                        if _time.time() > sess["expires_at"]:
                            err = AWSError("ExpiredToken", "Session token has expired", status_code=403, protocol=ctx.protocol or "rest-json")
                            status, hdrs, err_body = err.to_response(ctx.request_id)
                            hdrs["x-amzn-requestid"] = ctx.request_id
                            self._send(status, hdrs, err_body)
                            return
                        ctx.account_id = sess["account_id"]
                        ctx.extra["principal_arn"] = sess["principal_arn"]
                        if sess["role_arn"]:
                            role_name = sess["role_arn"].split("/")[-1]
                            with gateway.iam_service.db.transaction() as conn:
                                prows = conn.execute(
                                    "SELECT policy_json FROM iam_inline_policies WHERE account_id=? AND principal_type='role' AND principal_name=?",
                                    (sess["account_id"], role_name),
                                ).fetchall()
                            role_policies = [_json.loads(r["policy_json"]) for r in prows]
                            action = f"{ctx.service}:{ctx.operation or '*'}"
                            allowed, reason = evaluate_policies(role_policies, action, "*")
                            if not allowed:
                                err = AWSError("AccessDenied", reason, status_code=403, protocol=ctx.protocol or "rest-json")
                                status, hdrs, err_body = err.to_response(ctx.request_id)
                                hdrs["x-amzn-requestid"] = ctx.request_id
                                self._send(status, hdrs, err_body)
                                return
                    else:
                        err = AWSError("InvalidClientTokenId", "Unknown principal", status_code=403, protocol=ctx.protocol or "rest-json")
                        status, hdrs, err_body = err.to_response(ctx.request_id)
                        hdrs["x-amzn-requestid"] = ctx.request_id
                        self._send(status, hdrs, err_body)
                        return

                handler = gateway.registry.get_handler(ctx.service)
                if handler is None:
                    err = AWSError(
                        "ServiceUnavailable",
                        f"Service '{ctx.service}' is not implemented in LocalCloud native engine.",
                        status_code=501,
                        protocol=ctx.protocol or "rest-json",
                    )
                    status, hdrs, err_body = err.to_response(ctx.request_id)
                    hdrs["x-amzn-requestid"] = ctx.request_id
                    self._send(status, hdrs, err_body)
                    return

                try:
                    status, hdrs, resp_body = handler(ctx)
                except AWSError as exc:
                    status, hdrs, resp_body = exc.to_response(ctx.request_id, ctx.protocol or exc.protocol)
                except Exception as exc:
                    err = AWSError(
                        "InternalError",
                        f"Internal error: {exc}",
                        status_code=500,
                        protocol=ctx.protocol or "rest-json",
                    )
                    status, hdrs, resp_body = err.to_response(ctx.request_id)

                hdrs.setdefault("x-amzn-requestid", ctx.request_id)
                self._send(status, hdrs, resp_body)

            def _send(self, status: int, headers: dict[str, str], body: bytes) -> None:
                self.send_response(status)
                has_cl = any(k.lower() == "content-length" for k in headers)
                for k, v in headers.items():
                    self.send_header(k, v)
                if not has_cl:
                    self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if self.command != "HEAD" and body:
                    self.wfile.write(body)

            def do_GET(self) -> None:  # noqa: N802
                self._handle_all()

            def do_POST(self) -> None:  # noqa: N802
                self._handle_all()

            def do_PUT(self) -> None:  # noqa: N802
                self._handle_all()

            def do_DELETE(self) -> None:  # noqa: N802
                self._handle_all()

            def do_HEAD(self) -> None:  # noqa: N802
                self._handle_all()

        self._server = ThreadingHTTPServer((self.host, self.port), Handler)
        self.port = self._server.server_address[1]
        if background:
            self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
            self._thread.start()
        else:
            self._server.serve_forever()
        return self.port

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
