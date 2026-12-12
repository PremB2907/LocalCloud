from __future__ import annotations

import json
import subprocess
from typing import Any


class ContainerRuntime:
    """Restricted container runtime abstraction for LocalCloud-owned workloads."""

    OWNER_LABEL = "localcloud.owned=true"

    def is_available(self) -> bool:
        try:
            res = subprocess.run(
                ["docker", "info", "--format", "{{.ServerVersion}}"],
                capture_output=True,
                text=True,
                timeout=3,
            )
            return res.returncode == 0
        except Exception:
            return False

    def run_instance(
        self,
        instance_id: str,
        image: str = "alpine:3.20",
        cpus: str = "0.5",
        memory: str = "256m",
        account_id: str = "000000000000",
        region: str = "us-east-1",
    ) -> tuple[bool, str]:
        name = f"lc-ec2-{instance_id}"
        cmd = [
            "docker",
            "run",
            "-d",
            "--name",
            name,
            "--label",
            self.OWNER_LABEL,
            "--label",
            f"localcloud.instance_id={instance_id}",
            "--label",
            f"localcloud.account_id={account_id}",
            "--label",
            f"localcloud.region={region}",
            "--cpus",
            cpus,
            "--memory",
            memory,
            image,
            "sleep",
            "infinity",
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if res.returncode != 0:
            return False, res.stderr.strip() or "docker run failed"
        return True, res.stdout.strip()

    def verify_ownership(self, instance_id: str, account_id: str, region: str) -> tuple[bool, str]:
        res = subprocess.run(
            ["docker", "inspect", "--format", "{{json .Config.Labels}}", f"lc-ec2-{instance_id}"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if res.returncode != 0:
            return False, "Container not found"
        try:
            labels = json.loads(res.stdout.strip() or "{}")
        except json.JSONDecodeError:
            return False, "Invalid container labels"
        if labels.get("localcloud.owned") != "true":
            return False, "Container is not owned by LocalCloud"
        if labels.get("localcloud.instance_id") != instance_id:
            return False, "Container instance_id mismatch"
        if labels.get("localcloud.account_id") != account_id:
            return False, "Container account_id mismatch"
        if labels.get("localcloud.region") != region:
            return False, "Container region mismatch"
        return True, "OK"

    def stop_instance(self, instance_id: str) -> bool:
        res = subprocess.run(
            ["docker", "stop", "-t", "2", f"lc-ec2-{instance_id}"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        return res.returncode == 0

    def start_instance(self, instance_id: str) -> bool:
        res = subprocess.run(
            ["docker", "start", f"lc-ec2-{instance_id}"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        return res.returncode == 0

    def terminate_instance(self, instance_id: str) -> bool:
        res = subprocess.run(
            ["docker", "rm", "-f", f"lc-ec2-{instance_id}"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        return res.returncode == 0

    def exec_in_instance(self, instance_id: str, command: str, timeout: int = 15) -> tuple[int, str, str]:
        res = subprocess.run(
            ["docker", "exec", f"lc-ec2-{instance_id}", "sh", "-c", command],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return res.returncode, res.stdout, res.stderr

    def stats(self, instance_id: str) -> dict[str, Any] | None:
        res = subprocess.run(
            ["docker", "stats", "--no-stream", "--format", "{{json .}}", f"lc-ec2-{instance_id}"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if res.returncode != 0 or not res.stdout.strip():
            return None
        try:
            return json.loads(res.stdout.strip().splitlines()[0])
        except json.JSONDecodeError:
            return None

