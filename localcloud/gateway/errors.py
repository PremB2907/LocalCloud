from __future__ import annotations

import json
from xml.sax.saxutils import escape


class AWSError(Exception):
    """Structured AWS-compatible service error."""

    def __init__(
        self,
        code: str,
        message: str,
        status_code: int = 400,
        protocol: str = "rest-json",
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.protocol = protocol

    def to_response(self, request_id: str, protocol: str | None = None) -> tuple[int, dict[str, str], bytes]:
        proto = protocol or self.protocol
        if proto in {"aws-query", "ec2-query"}:
            xml = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                "<ErrorResponse>"
                "<Error>"
                "<Type>Sender</Type>"
                f"<Code>{escape(self.code)}</Code>"
                f"<Message>{escape(self.message)}</Message>"
                "</Error>"
                f"<RequestId>{escape(request_id)}</RequestId>"
                "</ErrorResponse>"
            )
            return self.status_code, {"Content-Type": "text/xml; charset=utf-8"}, xml.encode("utf-8")

        if proto == "rest-xml":
            xml = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                "<Error>"
                f"<Code>{escape(self.code)}</Code>"
                f"<Message>{escape(self.message)}</Message>"
                f"<RequestId>{escape(request_id)}</RequestId>"
                "</Error>"
            )
            return self.status_code, {"Content-Type": "application/xml; charset=utf-8"}, xml.encode("utf-8")

        if proto in {"aws-json-1.0", "aws-json-1.1"}:
            payload = json.dumps({"__type": self.code, "message": self.message}).encode("utf-8")
            return (
                self.status_code,
                {
                    "Content-Type": "application/x-amz-json-1.0" if proto == "aws-json-1.0" else "application/x-amz-json-1.1",
                    "x-amzn-errortype": self.code,
                },
                payload,
            )

        payload = json.dumps({"message": self.message, "code": self.code}).encode("utf-8")
        return (
            self.status_code,
            {"Content-Type": "application/json", "x-amzn-errortype": self.code},
            payload,
        )

