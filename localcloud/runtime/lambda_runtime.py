from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import threading
import uuid

from localcloud.gateway.errors import AWSError
from localcloud.runtime.containers import ContainerRuntime


MAX_OUTPUT_BYTES = 65536


def _read_bounded(stream, limit: int, chunks: list[bytes], truncated_flag: list[bool]) -> None:
    total = 0
    while True:
        data = stream.read(4096)
        if not data:
            break
        if total < limit:
            take = data[: limit - total]
            chunks.append(take)
            total += len(take)
            if len(take) < len(data):
                truncated_flag[0] = True
        else:
            truncated_flag[0] = True


class LambdaRuntimeProvider:
    """Restricted container-backed Lambda execution provider with explicit cleanup and bounded output."""

    DEFAULT_IMAGE = "public.ecr.aws/lambda/python:3.12"

    def __init__(
        self,
        mode: str = "docker",
        image: str = DEFAULT_IMAGE,
        runtime: ContainerRuntime | None = None,
    ) -> None:
        if mode not in {"docker", "trusted-subprocess"}:
            raise ValueError(f"Unsupported Lambda runtime mode: {mode}")
        self.mode = mode
        self.image = image
        self.runtime = runtime or ContainerRuntime()

    def _cleanup_container(self, container_name: str) -> None:
        try:
            subprocess.run(
                ["docker", "rm", "-f", container_name],
                capture_output=True,
                text=True,
                timeout=10,
            )
        except Exception:
            pass

    def execute(
        self,
        code_dir: Path,
        function_name: str,
        handler: str,
        region: str,
        env_vars: dict[str, str],
        event_bytes: bytes,
        timeout: int,
        memory_mb: int,
        account_id: str = "000000000000",
    ) -> tuple[int, str, str, bool]:
        """Execute a Lambda handler and return (returncode, stdout, stderr, timed_out)."""
        mod_name, func_name = handler.rsplit(".", 1)
        runner = (
            "import importlib, json, os, sys; "
            "sys.path.insert(0, '/var/task' if os.path.exists('/var/task') else '.'); "
            f"mod = importlib.import_module({mod_name!r}); "
            "event = json.loads(sys.stdin.read() or '{}'); "
            "ctx = type('Context', (), {'function_name': os.environ.get('AWS_LAMBDA_FUNCTION_NAME', '')})(); "
            f"res = getattr(mod, {func_name!r})(event, ctx); "
            "print('__LC_RESULT__' + json.dumps(res))"
        )

        if self.mode == "trusted-subprocess":
            env = {
                "PATH": os.environ.get("PATH", ""),
                "AWS_LAMBDA_FUNCTION_NAME": function_name,
                "AWS_REGION": region,
            }
            env.update(env_vars)
            try:
                proc = subprocess.run(
                    [sys.executable, "-c", runner],
                    input=event_bytes.decode("utf-8", errors="replace"),
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                    env=env,
                    cwd=code_dir,
                )
                return proc.returncode, proc.stdout[:MAX_OUTPUT_BYTES], proc.stderr[:MAX_OUTPUT_BYTES], False
            except subprocess.TimeoutExpired:
                return 1, "", "Task timed out", True

        if not self.runtime.is_available():
            raise AWSError(
                "ServiceUnavailableException",
                "Restricted Docker runtime is unavailable for Lambda execution",
                status_code=503,
                protocol="rest-json",
            )

        invocation_id = uuid.uuid4().hex[:12]
        safe_fn = "".join(c for c in function_name if c.isalnum() or c in "-_")[:20] or "fn"
        container_name = f"lc-lambda-{safe_fn}-{invocation_id}"

        cmd = [
            "docker",
            "run",
            "--rm",
            "-i",
            "--name",
            container_name,
            "--label",
            "localcloud.owned=true",
            "--label",
            f"localcloud.invocation_id={invocation_id}",
            "--label",
            f"localcloud.account_id={account_id}",
            "--label",
            f"localcloud.region={region}",
            "--label",
            f"localcloud.lambda_function={function_name}",
            "--user",
            "65534:65534",
            "--read-only",
            "--tmpfs",
            "/tmp:rw,noexec,nosuid,size=64m",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges:true",
            "--network=none",
            "--cpus=0.5",
            f"--memory={max(128, memory_mb)}m",
            "--pids-limit=64",
            "-v",
            f"{code_dir}:/var/task:ro",
            "-e",
            f"AWS_LAMBDA_FUNCTION_NAME={function_name}",
            "-e",
            f"AWS_REGION={region}",
            "--entrypoint",
            "python3",
        ]
        for k, v in env_vars.items():
            cmd.extend(["-e", f"{k}={v}"])
        cmd.extend([self.image, "-c", runner])

        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        out_chunks: list[bytes] = []
        err_chunks: list[bytes] = []
        out_trunc = [False]
        err_trunc = [False]
        t_out = threading.Thread(target=_read_bounded, args=(proc.stdout, MAX_OUTPUT_BYTES, out_chunks, out_trunc), daemon=True)
        t_err = threading.Thread(target=_read_bounded, args=(proc.stderr, MAX_OUTPUT_BYTES, err_chunks, err_trunc), daemon=True)
        t_out.start()
        t_err.start()

        timed_out = False
        try:
            if proc.stdin:
                proc.stdin.write(event_bytes)
                proc.stdin.close()
            proc.wait(timeout=timeout + 2)
        except subprocess.TimeoutExpired:
            timed_out = True
            proc.kill()
            self._cleanup_container(container_name)
        finally:
            t_out.join(timeout=1.0)
            t_err.join(timeout=1.0)
            if timed_out:
                self._cleanup_container(container_name)

        stdout = b"".join(out_chunks).decode("utf-8", errors="replace")
        stderr = b"".join(err_chunks).decode("utf-8", errors="replace")
        if out_trunc[0]:
            stdout += "\n[TRUNCATED]"
        if err_trunc[0]:
            stderr += "\n[TRUNCATED]"
        if timed_out:
            return 1, stdout, stderr or "Task timed out", True
        return proc.returncode or 0, stdout, stderr, False
