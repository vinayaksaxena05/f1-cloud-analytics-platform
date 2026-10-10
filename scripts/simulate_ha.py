"""SIMULATION (local, no AWS): load balancing, health checks, instance replacement
and target-tracking scale-out for the production reference architecture.

Nothing here is deployed. Real processes running app/api.py stand in for EC2
instances in two "Availability Zones"; an in-process round-robin balancer with
ALB-style health checks stands in for the Application Load Balancer; a small
control loop stands in for the EC2 Auto Scaling group.

Scenario:
  1. launch 2 instances (one per AZ), wait until both pass health checks
  2. 40 requests -> show round-robin distribution
  3. hard-kill one instance (simulated instance/AZ failure)
  4. keep sending requests; balancer marks the target unhealthy after the
     unhealthy threshold; ASG loop launches a replacement in the same AZ
  5. traffic spike -> requests-per-target above target -> scale out to 3

    python scripts/simulate_ha.py      # writes docs/evidence/ha-simulation.md
"""

from __future__ import annotations

import itertools
import json
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "docs" / "evidence" / "ha-simulation.md"
LAKE = ROOT / "data_cache"

HEALTH_INTERVAL_S = 1.0          # ALB default is 30 s; compressed for the demo
HEALTHY_THRESHOLD = 2            # consecutive passes to enter service
UNHEALTHY_THRESHOLD = 2          # consecutive failures to leave service
TARGET_REQUESTS_PER_INSTANCE = 15  # target-tracking: ALBRequestCountPerTarget per window
MIN_SIZE, MAX_SIZE = 2, 4


@dataclass
class Target:
    instance_id: str
    az: str
    port: int
    process: subprocess.Popen
    healthy: bool = False
    passes: int = 0
    failures: int = 0
    served: int = 0


@dataclass
class Simulation:
    targets: list[Target] = field(default_factory=list)
    log: list[str] = field(default_factory=list)
    next_port: itertools.count = field(default_factory=lambda: itertools.count(8201))
    next_id: itertools.count = field(default_factory=lambda: itertools.count(1))
    started: float = field(default_factory=time.time)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def note(self, message: str) -> None:
        line = f"t+{time.time() - self.started:5.1f}s  {message}"
        self.log.append(line)
        print(line, flush=True)

    def launch(self, az: str, reason: str) -> Target:
        port = next(self.next_port)
        instance_id = f"i-sim{next(self.next_id):03d}-{az}"
        process = subprocess.Popen(
            [sys.executable, str(ROOT / "app" / "api.py"), "--port", str(port), "--lake", str(LAKE),
             "--instance-id", instance_id],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        target = Target(instance_id, az, port, process)
        with self.lock:
            self.targets.append(target)
        self.note(f"ASG launch {instance_id} in {az} on :{port} ({reason})")
        return target

    def health_check_once(self) -> None:
        for target in list(self.targets):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{target.port}/health", timeout=0.8) as resp:
                    ok = resp.status == 200
            except (urllib.error.URLError, ConnectionError, TimeoutError, OSError):
                ok = False
            if ok:
                target.passes, target.failures = target.passes + 1, 0
                if not target.healthy and target.passes >= HEALTHY_THRESHOLD:
                    target.healthy = True
                    self.note(f"LB  {target.instance_id} -> healthy (in service)")
            else:
                target.failures, target.passes = target.failures + 1, 0
                if target.healthy and target.failures >= UNHEALTHY_THRESHOLD:
                    target.healthy = False
                    self.note(f"LB  {target.instance_id} -> UNHEALTHY after {target.failures} failed checks "
                              "(removed from rotation)")

    def asg_reconcile(self) -> None:
        """Replace unhealthy instances; keep at least MIN_SIZE in service, balanced across AZs."""
        for target in list(self.targets):
            dead = target.process.poll() is not None
            if dead and target.failures >= UNHEALTHY_THRESHOLD:
                with self.lock:
                    self.targets.remove(target)
                self.note(f"ASG terminate {target.instance_id} (failed ELB health check)")
                self.launch(target.az, "replacement, same AZ")

    def wait_until(self, condition, timeout_s: float = 30.0) -> None:
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            self.health_check_once()
            self.asg_reconcile()
            if condition():
                return
            time.sleep(HEALTH_INTERVAL_S)
        raise TimeoutError("simulation condition not met")

    def in_service(self) -> list[Target]:
        return [t for t in self.targets if t.healthy]


def send_requests(sim: Simulation, count: int) -> dict[str, int]:
    """Round-robin over in-service targets. A connection failure is a 502 (as an ALB returns)."""
    results = {"ok": 0, "502": 0}
    rr = itertools.count()
    for _ in range(count):
        pool = sim.in_service()
        if not pool:
            results["502"] += 1
            continue
        target = pool[next(rr) % len(pool)]
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{target.port}/api/team-standings", timeout=2) as resp:
                instance = json.loads(resp.read())["instance"]
                assert instance == target.instance_id
                target.served += 1
                results["ok"] += 1
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError):
            results["502"] += 1
        sim.health_check_once()
    return results


def main() -> int:
    if not (LAKE / "curated").is_dir():
        print("Run scripts/sync_curated.py first (needs data_cache/curated).")
        return 1
    sim = Simulation()
    try:
        sim.note("SIMULATION START - local processes stand in for EC2; nothing is deployed")
        sim.launch("az-a", "initial capacity")
        sim.launch("az-b", "initial capacity")
        sim.wait_until(lambda: len(sim.in_service()) == 2)

        result = send_requests(sim, 40)
        dist = {t.instance_id: t.served for t in sim.targets}
        sim.note(f"40 requests: {result} distribution {dist}")

        victim = sim.targets[0]
        victim.process.kill()
        sim.note(f"FAULT INJECTION: killed {victim.instance_id} (simulated instance/AZ failure)")
        result = send_requests(sim, 20)
        sim.note(f"20 requests during failure: {result} (502s until health checks remove the target)")
        sim.wait_until(lambda: len(sim.in_service()) == 2)
        sim.note(f"capacity restored: in service {[t.instance_id for t in sim.in_service()]}")
        result = send_requests(sim, 20)
        sim.note(f"20 requests after replacement: {result}")

        for t in sim.targets:
            t.served = 0
        window = 60
        result = send_requests(sim, window)
        per_target = window / len(sim.in_service())
        sim.note(f"traffic spike: {window} requests in window -> {per_target:.0f} per target "
                 f"(target {TARGET_REQUESTS_PER_INSTANCE})")
        if per_target > TARGET_REQUESTS_PER_INSTANCE and len(sim.targets) < MAX_SIZE:
            sim.launch("az-a", "target-tracking scale-out")
            sim.wait_until(lambda: len(sim.in_service()) == 3)
            sim.note(f"scaled out: {len(sim.in_service())} in service across "
                     f"{sorted({t.az for t in sim.in_service()})}")
        sim.note("SIMULATION END")
    finally:
        for target in sim.targets:
            if target.process.poll() is None:
                target.process.terminate()

    OUTPUT.write_text(
        "# HA Simulation Output (SIMULATED - not deployed)\n\n"
        "Produced by `python scripts/simulate_ha.py`. Local `app/api.py` processes stand in for EC2 instances, "
        "an in-process balancer with ALB-style health checks for the ALB, and a control loop for the Auto Scaling "
        "group. Health-check timings are compressed (1 s interval instead of 30 s).\n\n```text\n"
        + "\n".join(sim.log) + "\n```\n",
        encoding="utf-8",
    )
    print(f"wrote {OUTPUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
