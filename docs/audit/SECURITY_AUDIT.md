# Security Audit (Milestone 0)

## Findings in Existing Repository
1. **Docker Socket Exposure**: `compose.yaml` mounts `/var/run/docker.sock:/var/run/docker.sock` directly into the emulator container.
2. **Loopback Binding**: `app/config.py` enforces loopback HTTP URLs for `FLOCI_ENDPOINT_URL`, and `run.py` binds to `127.0.0.1:5000`. This good practice must be preserved in the native gateway.
3. **Environment Secrets**: `.env` exists in the workspace root and must never be committed, printed, or included in artifacts/logs.
4. **In-Memory State**: Process-local sets/dicts lack isolation between accounts/regions and do not survive restarts.
5. **Input & Path Safety**: Native S3 blob storage must enforce strict path-traversal prevention, atomic writes, and symlink rejection.
6. **XML Parsing**: Native REST-XML and AWS Query/EC2 Query parsers must be hardened against XXE (using `defusedxml` or safe stdlib `xml.etree.ElementTree` with entity/DTD rejection).
7. **SSRF & External Network**: Native SNS HTTP/HTTPS and email delivery must disable external network delivery by default.

