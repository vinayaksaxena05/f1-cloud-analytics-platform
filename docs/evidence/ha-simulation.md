# HA Simulation Output (SIMULATED - not deployed)

Produced by `python scripts/simulate_ha.py`. Local `app/api.py` processes stand in for EC2 instances, an in-process balancer with ALB-style health checks for the ALB, and a control loop for the Auto Scaling group. Health-check timings are compressed (1 s interval instead of 30 s).

```text
t+  0.0s  SIMULATION START - local processes stand in for EC2; nothing is deployed
t+  0.0s  ASG launch i-sim001-az-a in az-a on :8201 (initial capacity)
t+  0.0s  ASG launch i-sim002-az-b in az-b on :8202 (initial capacity)
t+  1.7s  LB  i-sim001-az-a -> healthy (in service)
t+  1.7s  LB  i-sim002-az-b -> healthy (in service)
t+  4.9s  40 requests: {'ok': 40, '502': 0} distribution {'i-sim001-az-a': 20, 'i-sim002-az-b': 20}
t+  4.9s  FAULT INJECTION: killed i-sim001-az-a (simulated instance/AZ failure)
t+  6.6s  LB  i-sim001-az-a -> UNHEALTHY after 2 failed checks (removed from rotation)
t+ 22.0s  20 requests during failure: {'ok': 19, '502': 1} (502s until health checks remove the target)
t+ 22.8s  ASG terminate i-sim001-az-a (failed ELB health check)
t+ 22.8s  ASG launch i-sim003-az-a in az-a on :8203 (replacement, same AZ)
t+ 24.9s  LB  i-sim003-az-a -> healthy (in service)
t+ 24.9s  capacity restored: in service ['i-sim002-az-b', 'i-sim003-az-a']
t+ 26.6s  20 requests after replacement: {'ok': 20, '502': 0}
t+ 31.6s  traffic spike: 60 requests in window -> 30 per target (target 15)
t+ 31.6s  ASG launch i-sim004-az-a in az-a on :8204 (target-tracking scale-out)
t+ 33.1s  LB  i-sim004-az-a -> healthy (in service)
t+ 33.1s  scaled out: 3 in service across ['az-a', 'az-b']
t+ 33.1s  SIMULATION END
```
