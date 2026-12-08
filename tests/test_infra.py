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


# ------------------------------------------------------------------ hosted APEX stack
def _hosting() -> dict:
    return load_template(TEMPLATES["hosting"])["Resources"]


def test_site_bucket_is_private_and_readable_only_by_this_distribution():
    resources = _hosting()
    props = resources["SiteBucket"]["Properties"]
    assert all(props["PublicAccessBlockConfiguration"].values())
    assert props["VersioningConfiguration"]["Status"] == "Enabled"
    raw = resources["SiteBucketPolicy"]["Properties"]["PolicyDocument"]["Statement"]
    # CloudFront grants exist only in cloudfront mode (Fn::If -> statement | NoValue).
    statements = [st["Fn::If"][1] if "Fn::If" in st else st for st in raw]
    assert all(st["Fn::If"][2] == {"Ref": "AWS::NoValue"} for st in raw if "Fn::If" in st)
    allows = [s for s in statements if s["Effect"] == "Allow"]
    assert allows and all(s["Principal"] == {"Service": "cloudfront.amazonaws.com"} for s in allows)
    assert all("AWS:SourceArn" in s["Condition"]["StringEquals"] for s in allows)
    assert "s3:PutObject" not in json.dumps(allows)


def test_api_is_reachable_only_through_cloudfront_oac():
    resources = _hosting()
    # Target mode: AWS_IAM (CloudFront OAC only). Interim mode: public, but the Invoke
    # permission is limited to calls made through the URL.
    assert resources["ApiFunctionUrl"]["Properties"]["AuthType"] == {"Fn::If": ["UseCloudFront", "AWS_IAM", "NONE"]}
    assert resources["PublicInvokeViaUrlPermission"]["Properties"]["InvokedViaFunctionUrl"] is True
    assert resources["PublicInvokeViaUrlPermission"]["Condition"] == "UseLambdaUrl"
    for name in ("Distribution", "SiteOriginAccessControl", "RouterFunction", "CloudFrontRequestsAlarm"):
        assert resources[name]["Condition"] == "UseCloudFront"
    for name in ("ApiUrlPermissionForCloudFront", "ApiInvokePermissionForCloudFront"):
        props = resources[name]["Properties"]
        assert props["Principal"] == "cloudfront.amazonaws.com" and "SourceArn" in props
    origins = resources["Distribution"]["Properties"]["DistributionConfig"]["Origins"]
    assert all("OriginAccessControlId" in o for o in origins)


def test_https_only_and_security_headers():
    config = _hosting()["Distribution"]["Properties"]["DistributionConfig"]
    behaviors = [config["DefaultCacheBehavior"], *config["CacheBehaviors"]]
    assert {b["ViewerProtocolPolicy"] for b in behaviors} <= {"redirect-to-https", "https-only"}
    assert all("ResponseHeadersPolicyId" in b for b in behaviors)
    headers = _hosting()["SecurityHeadersPolicy"]["Properties"]["ResponseHeadersPolicyConfig"]["SecurityHeadersConfig"]
    assert headers["StrictTransportSecurity"]["AccessControlMaxAgeSec"] >= 31536000
    assert "frame-ancestors 'none'" in headers["ContentSecurityPolicy"]["ContentSecurityPolicy"]


def test_worker_concurrency_and_runtime_are_bounded():
    resources = _hosting()
    template = load_template(TEMPLATES["hosting"])
    assert template["Parameters"]["WorkerConcurrency"]["MaxValue"] <= 3
    assert resources["WorkerEventSource"]["Properties"]["BatchSize"] == 1
    queue = resources["JobQueue"]["Properties"]
    assert queue["RedrivePolicy"]["maxReceiveCount"] == 3
    assert template["Parameters"]["WorkerTimeoutSeconds"]["MaxValue"] <= 900


def test_worker_cannot_write_etl_owned_datasets_or_the_protected_season():
    from _common import load_config

    statements = _statements(_hosting()["WorkerRole"])
    writes = [s for s in statements if s["Effect"] == "Allow" and "s3:PutObject" in json.dumps(s["Action"])]
    targets = json.dumps([s["Resource"] for s in writes])
    for owned in ("race_results", "driver_race_pace", "tyre_stints", "pit_stops", "race_conditions"):
        assert owned not in targets
    deny = next(s for s in statements if s["Effect"] == "Deny")
    protected = load_config()["seasons"]["protected"]
    for season in protected:  # the template's explicit Deny must match config/project.toml
        for zone in ("raw", "processed", "curated"):
            assert f"/{zone}/{season}/*" in json.dumps(deny["Resource"])


def test_new_roles_are_least_privilege():
    for role in ("ApiRole", "WorkerRole"):
        statements = _statements(_hosting()[role])
        actions = [a for s in statements for a in ([s["Action"]] if isinstance(s["Action"], str) else s["Action"])]
        assert not any(a.endswith(":*") or a == "*" for a in actions), role
        assert "s3:DeleteObject" not in actions
        wildcard = [s for s in statements if s.get("Resource") == "*"]
        # Only actions without resource-level permissions may use "*": CloudWatch reads and
        # listing the worker's own event-source mapping.
        actions_on_star = [a for st in wildcard for a in ([st["Action"]] if isinstance(st["Action"], str) else st["Action"])]
        assert all(a.startswith("cloudwatch:") or a == "lambda:ListEventSourceMappings" for a in actions_on_star), role
    # Toggling the trigger is limited to the worker function's mappings.
    for role in ("ApiRole", "WorkerRole"):
        toggles = [st for st in _statements(_hosting()[role]) if st["Action"] == "lambda:UpdateEventSourceMapping"]
        assert toggles and all("lambda:FunctionArn" in st["Condition"]["StringEquals"] for st in toggles)


def test_cost_guard_refuses_billable_cloudfront_and_lambda_options():
    distribution = {"Type": "AWS::CloudFront::Distribution", "Properties": {"DistributionConfig": {
        "Logging": {"Bucket": "x"}, "WebACLId": "arn", "DefaultCacheBehavior": {
            "ViewerProtocolPolicy": "allow-all", "LambdaFunctionAssociations": [{}]},
        "Origins": [{"OriginShield": {"Enabled": True}}]}}}
    url = {"Type": "AWS::Lambda::Url", "Properties": {"AuthType": "NONE"}}  # public and no invocation alarm
    esm = {"Type": "AWS::Lambda::EventSourceMapping", "Properties": {}}
    violations = " ".join(cost_guard_violations({"Resources": {"D": distribution, "U": url, "E": esm}}))
    for phrase in ("standard logs", "WAF", "Lambda@Edge", "Origin Shield", "plain HTTP", "AWS_IAM", "MaximumConcurrency"):
        assert phrase in violations


def test_api_bundle_is_stdlib_only_and_small():
    from package_lambda import build_zip, package_files
    names = [p.as_posix() for p in package_files("api")]
    assert any(n.endswith("app/hosted_api.py") for n in names)
    for path in package_files("api"):
        text = path.read_text(encoding="utf-8")
        assert "import duckdb" not in text and "import fastapi" not in text and "from fastapi" not in text
    data, _ = build_zip("api")
    assert len(data) < 100_000


def test_public_function_url_requires_an_invocation_alarm():
    url = {"Type": "AWS::Lambda::Url", "Properties": {"AuthType": "NONE"}}
    alarm = {"Type": "AWS::CloudWatch::Alarm", "Properties": {"Namespace": "AWS/Lambda", "MetricName": "Invocations"}}
    assert cost_guard_violations({"Resources": {"U": url}})
    assert cost_guard_violations({"Resources": {"U": url, "A": alarm}}) == []
