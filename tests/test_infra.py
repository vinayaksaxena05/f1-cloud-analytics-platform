"""Static checks on the CloudFormation templates (no AWS calls)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from _cfn import TEMPLATES, cost_guard_violations, count_alarms, load_template

REFERENCE = Path(__file__).resolve().parents[1] / "infra" / "reference" / "production-ha.yaml"


@pytest.mark.parametrize("layer", sorted(TEMPLATES))
def test_deployed_templates_pass_cost_guard(layer):
    assert cost_guard_violations(load_template(TEMPLATES[layer])) == []


def test_reference_ha_template_is_refused_by_cost_guard():
    violations = " ".join(cost_guard_violations(load_template(REFERENCE)))
    for billable in ("NatGateway", "EIP", "LoadBalancer", "AutoScalingGroup", "LaunchTemplate"):
        assert billable in violations


def test_reference_ha_template_requires_explicit_cost_acknowledgement():
    template = load_template(REFERENCE)
    parameter = template["Parameters"]["AcknowledgeBillableResources"]
    assert "Default" not in parameter
    assert "CostAcknowledged" in template["Rules"]


def test_interface_endpoint_would_be_refused():
    template = {"Resources": {"Ep": {"Type": "AWS::EC2::VPCEndpoint", "Properties": {"VpcEndpointType": "Interface"}}}}
    assert cost_guard_violations(template)


def test_on_demand_dynamodb_and_kms_would_be_refused():
    template = {"Resources": {"T": {"Type": "AWS::DynamoDB::Table", "Properties": {
        "BillingMode": "PAY_PER_REQUEST", "SSESpecification": {"SSEEnabled": True}}}}}
    assert len(cost_guard_violations(template)) == 2


def test_alarm_budget():
    assert sum(count_alarms(load_template(path)) for path in TEMPLATES.values()) <= 10


def _statements(role: dict) -> list[dict]:
    return [s for policy in role["Properties"]["Policies"] for s in policy["PolicyDocument"]["Statement"]]


def test_lambda_role_is_least_privilege():
    template = load_template(TEMPLATES["app"])
    statements = _statements(template["Resources"]["EtlRole"])
    actions = [a for s in statements for a in ([s["Action"]] if isinstance(s["Action"], str) else s["Action"])]
    assert not any(a.endswith(":*") or a == "*" for a in actions)
    assert "s3:DeleteObject" not in actions
    # Only the ENI statement may use Resource "*" (EC2 has no resource-level permissions for it).
    wildcard = [s for s in statements if s.get("Resource") == "*"]
    assert len(wildcard) == 1 and all(a.startswith("ec2:") for a in wildcard[0]["Action"])
    # Raw zone is read-only.
    raw_writers = [s for s in statements if "s3:PutObject" in s["Action"] and "raw/" in json.dumps(s["Resource"])]
    assert raw_writers == []


def test_bucket_is_private_encrypted_versioned_and_retained():
    bucket = load_template(TEMPLATES["storage"])["Resources"]["DataLakeBucket"]
    props = bucket["Properties"]
    assert bucket["DeletionPolicy"] == "Retain"
    assert all(props["PublicAccessBlockConfiguration"].values())
    assert props["VersioningConfiguration"]["Status"] == "Enabled"
    assert props["BucketEncryption"]["ServerSideEncryptionConfiguration"][0]["ServerSideEncryptionByDefault"]["SSEAlgorithm"] == "AES256"


def test_network_has_no_internet_path():
    resources = load_template(TEMPLATES["network"])["Resources"]
    types = {r["Type"] for r in resources.values()}
    assert not types & {"AWS::EC2::InternetGateway", "AWS::EC2::NatGateway", "AWS::EC2::EIP", "AWS::EC2::Route"}
    subnets = [r for r in resources.values() if r["Type"] == "AWS::EC2::Subnet"]
    assert len(subnets) == 2 and all(s["Properties"]["MapPublicIpOnLaunch"] is False for s in subnets)


def test_lambda_package_excludes_heavy_modules():
    from package_lambda import build_zip, package_files
    names = [p.as_posix() for p in package_files()]
    assert not any(name.endswith("etl/telemetry.py") for name in names)
    first, digest_a = build_zip()
    second, digest_b = build_zip()
    assert digest_a == digest_b and len(first) < 100_000
