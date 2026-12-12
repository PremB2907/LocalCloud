# Regression Report — Closed (0 Failures, 0 Skips)

Full suite `.venv/bin/pytest -ra --tb=short`: **113 passed, 0 failed, 0 skipped in 30.80s**.

## Resolved Regressions
1. **`test_sts_operations`**: Updated test to create the IAM role before calling `sts.assume_role` (reflecting P0.4 role-existence validation).
2. **`test_api_gateway_dashboard_lists_http_apis_and_routes`**:
   - Fixed `localcloud/services/apigatewayv2/service.py` to return camelCase REST-JSON fields (`integrationId`, `routeId`, `routeKey`, `target`, `stageName`, `items`).
   - Wired `/execute-api/{apiId}/{stage}/{path}` in `localcloud/gateway/router.py` and `APIGatewayV2Service._invoke_http` to invoke native Lambda functions.
3. **`test_ec2_dashboard_launch_stop_start_and_terminate`**:
   - Updated `app/services/ec2.py` to filter Docker containers by `label=localcloud.owned=true` and `label=localcloud.instance_id={instance_id}` instead of `io.floci.*` labels.
4. **`test_ec2_dashboard_key_pair_connect_command_and_reboot`**:
   - Updated `localcloud/services/ssm/service.py` to generate 36-character UUID `CommandId` values (`str(uuid.uuid4())`) required by `botocore` `GetCommandInvocation` parameter validation.
