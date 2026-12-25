# LocalCloud vs LocalStack — comparative experiment

## What this measures
Five paired blocks, each with 100 S3 4 KiB put/get cycles, 100 DynamoDB 1,024-character item put/get cycles (consistent reads), 100 standard SQS send/receive/delete cycles, and 10 EventBridge→SQS event delivery/acknowledgement cycles. Each target therefore has 1,550 scheduled cycles (3,100 total), with separately recorded warm-ups, fresh per-block resource names, matching synthetic request data, fresh HTTP connections, header-based SigV4, one client, no SDK retries, and manually verified payloads. Block order alternates LC→LS and LS→LC. Each block creates new resources and only deletes its own. A 10 ms event polling sleep and 5 s post-publication observation deadline apply; requests have a 5 s timeout. The normal short-poll SQS workflow requires one receive to return the sent message; that is a test case, not a guarantee of AWS's standard-queue semantics.

Latency statistics use successful measured cycles only; report success/failure/not-run counts together with the metrics. The reported rate includes measured failure times, excludes setup/warm-up/cleanup, and is not saturated throughput. Block medians are recorded; five blocks share one process lifetime and are not five independent hosts or cold starts. Do not combine the earlier unsigned raw-HTTP results in the paper with this signed comparison. This is a comparison of the two installed local deployment profiles (native Python vs Docker), not an isolation of algorithmic performance or a comparison against real AWS. Neither profile should be exposed to a public network.

## Run on Prem's Ubuntu workstation
Check that ports 14666 and 14566 are free and use separate terminals. Keep any normal LocalCloud installation and its state untouched; this benchmark uses a new temporary directory.

### Terminal 1: LocalCloud
Use the precise source version evaluated in the paper if available. If using a later Git checkout, disclose its commit and do not substitute the archive fingerprint for it.

```bash
cd "/home/prem/Prem Projects/LocalCloud"
git rev-parse HEAD
git status --short
export LOCALCLOUD_HOST=127.0.0.1
export LOCALCLOUD_PORT=14666
export LOCALCLOUD_DATA_DIR="$(mktemp -d)"
# The supplied engine defaults to permissive mode. Do not select strict mode for this study.
.venv/bin/python -m localcloud
```

### Terminal 2: LocalStack
Current LocalStack releases use an account and auth token. Use a plan you are authorized to use that supports the four services and snapshot persistence (if not, record the actual configuration and report that durability modes differ). Obtain a token at https://app.localstack.cloud/; no AWS account or real AWS credentials are needed. Keep the token out of files, command history, chat, and research artifacts. The following starts a dedicated container (no host Docker socket required for this workload).

```bash
sudo docker pull localstack/localstack:latest
LS_IMAGE="$(sudo docker image inspect localstack/localstack:latest --format '{{index .RepoDigests 0}}')"
printf '%s\n' "$LS_IMAGE"
read -rsp "LocalStack auth token: " LOCALSTACK_AUTH_TOKEN; echo
export LOCALSTACK_AUTH_TOKEN
sudo --preserve-env=LOCALSTACK_AUTH_TOKEN docker run -d --rm \
  --name lc-research-localstack -p 127.0.0.1:14566:4566 \
  -e LOCALSTACK_AUTH_TOKEN -e SQS_ENDPOINT_STRATEGY=dynamic -e PERSISTENCE=1 \
  "$LS_IMAGE"
unset LOCALSTACK_AUTH_TOKEN
curl --fail http://127.0.0.1:14566/_localstack/health
```
If licensing/startup prevents the health check, resolve it with the official docs. Never skip the competitor or invent numbers. Record actual version/digest, plan, persistence setting, and hardware. LocalStack's snapshot configuration and LocalCloud's SQLite WAL are different implementations, not guaranteed equivalent durability.

Official resources: https://docs.localstack.cloud/aws/getting-started/installation/ ; https://docs.localstack.cloud/aws/getting-started/auth-token/ ; https://docs.localstack.cloud/aws/developer-tools/snapshots/persistence/

### Terminal 3: run the benchmark
Extract the ZIP and navigate to the folder holding this script. Replace the version and plan placeholders **with actual values**, including whether persistence was enabled. The benchmark only makes loopback requests, uses hardcoded synthetic test/test signing, and requires standard Python 3.10+.

```bash
python3 compare_localcloud_localstack.py \
  --localcloud http://127.0.0.1:14666 \
  --localstack http://127.0.0.1:14566 \
  --localcloud-version "ACTUAL_COMMIT_OR_ARCHIVE_SHA256" \
  --localstack-version "ACTUAL_IMAGE_DIGEST_AND_VERSION" \
  --localstack-plan "ACTUAL_PLAN; PERSISTENCE=1; native-vs-Docker" \
  --output comparison_results.json | tee comparison_console.log
```

Do not change cycle counts, tune one target, run an additional workload, or hide failures for the final comparison. Stop other resource-intensive applications if possible. Return **comparison_results.json**, the console output and version/configuration details. If the command reports failures, retain the JSON; it records each attempted cycle and setup errors, allowing diagnosis. Only repeat with a documented reason and preserve prior runs.

The bundled `localcloud_only_results.json` is a native-only harness exercise on the research environment. It is not a paired comparison.

### Stop
Ctrl+C in Terminal 1, then `sudo docker stop lc-research-localstack` for the dedicated comparison container. Do not remove pre-existing containers or volumes.
