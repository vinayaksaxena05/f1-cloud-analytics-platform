"""CloudFormation helpers: template loading, cost guard, idempotent stack deploys."""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

import yaml

from _common import ROOT

logger = logging.getLogger("f1cap.cfn")

TEMPLATES = {
    "storage": ROOT / "infra" / "cloudformation" / "storage.yaml",
    "network": ROOT / "infra" / "cloudformation" / "network.yaml",
    "app": ROOT / "infra" / "cloudformation" / "app.yaml",
    "hosting": ROOT / "infra" / "cloudformation" / "hosting.yaml",
}

# Cost guard. Only resource types verified as no-charge (or approved, tiny,
# credit-funded S3 usage) may be deployed. Anything else - NAT gateways, EIPs,
# interface endpoints, EC2, load balancers, RDS, KMS keys - is refused before
# any API call. See docs/cost-report.md.
ALLOWED_RESOURCE_TYPES = frozenset({
    "AWS::S3::Bucket", "AWS::S3::BucketPolicy",
    "AWS::DynamoDB::Table",
    "AWS::EC2::VPC", "AWS::EC2::Subnet", "AWS::EC2::RouteTable",
    "AWS::EC2::SubnetRouteTableAssociation", "AWS::EC2::SecurityGroup",
    "AWS::EC2::VPCEndpoint",  # Gateway type only - enforced below
    "AWS::IAM::Role",
    "AWS::Lambda::Function", "AWS::Lambda::Permission", "AWS::Lambda::EventInvokeConfig",
    "AWS::Logs::LogGroup",
    "AWS::SQS::Queue",
    "AWS::SNS::Topic", "AWS::SNS::Subscription",
    "AWS::CloudWatch::Alarm",
    # Hosted APEX (docs/hosting-architecture.md). CloudFront pay-as-you-go has an
    # always-free allowance of 1 TB transfer, 10M requests and 2M CloudFront
    # Function invocations per month; OAC, cache/response-header policies and
    # Lambda function URLs carry no charge of their own.
    "AWS::CloudFront::Distribution", "AWS::CloudFront::OriginAccessControl", "AWS::CloudFront::Function",
    "AWS::CloudFront::CachePolicy", "AWS::CloudFront::ResponseHeadersPolicy",
    "AWS::Lambda::Url", "AWS::Lambda::EventSourceMapping",
})
MAX_LAMBDA_MEMORY_MB = 2048
MAX_WORKER_CONCURRENCY = 3
MAX_ALARMS_TOTAL = 10  # CloudWatch free tier: 10 standard-resolution alarm metrics


class _CfnLoader(yaml.SafeLoader):
    """YAML loader that understands CloudFormation short-form intrinsics."""


def _intrinsic(loader: yaml.Loader, tag_suffix: str, node: yaml.Node) -> dict[str, Any]:
    name = "Ref" if tag_suffix == "Ref" else f"Fn::{tag_suffix}"
    if isinstance(node, yaml.ScalarNode):
        value: Any = loader.construct_scalar(node)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    else:
        value = loader.construct_mapping(node, deep=True)
    return {name: value}


_CfnLoader.add_multi_constructor("!", _intrinsic)


def load_template(path: Path) -> dict[str, Any]:
    return yaml.load(path.read_text(encoding="utf-8"), Loader=_CfnLoader)


def cost_guard_violations(template: dict[str, Any]) -> list[str]:
    violations = []
    for logical_id, resource in template.get("Resources", {}).items():
        resource_type = resource["Type"]
        if resource_type not in ALLOWED_RESOURCE_TYPES:
            violations.append(f"{logical_id}: {resource_type} is not on the zero-cost allowlist")
        if resource_type == "AWS::EC2::VPCEndpoint":
            if resource["Properties"].get("VpcEndpointType") != "Gateway":
                violations.append(f"{logical_id}: only Gateway endpoints are free (interface endpoints bill hourly)")
        if resource_type == "AWS::DynamoDB::Table":
            props = resource["Properties"]
            if props.get("BillingMode") != "PROVISIONED":
                violations.append(f"{logical_id}: on-demand DynamoDB has no free tier")
            if props.get("PointInTimeRecoverySpecification", {}).get("PointInTimeRecoveryEnabled"):
                violations.append(f"{logical_id}: PITR is billed per GB-month")
            if props.get("SSESpecification", {}).get("SSEEnabled"):
                violations.append(f"{logical_id}: KMS-based SSE adds KMS request charges")
        if resource_type == "AWS::S3::Bucket":
            props = resource["Properties"]
            if "ReplicationConfiguration" in props:
                violations.append(f"{logical_id}: cross-Region replication is not approved")
            for rule in props.get("BucketEncryption", {}).get("ServerSideEncryptionConfiguration", []):
                if rule["ServerSideEncryptionByDefault"]["SSEAlgorithm"] != "AES256":
                    violations.append(f"{logical_id}: only SSE-S3 (AES256) avoids KMS charges")
        if resource_type == "AWS::Lambda::Function":
            props = resource["Properties"]
            if "ProvisionedConcurrencyConfig" in props or props.get("EphemeralStorage", {}).get("Size", 512) > 512:
                violations.append(f"{logical_id}: provisioned concurrency / extra ephemeral storage are billed")
            if "SnapStart" in props:
                violations.append(f"{logical_id}: SnapStart caching is billed for Python")
            memory = props.get("MemorySize")
            if isinstance(memory, int) and memory > MAX_LAMBDA_MEMORY_MB:
                violations.append(f"{logical_id}: memory above {MAX_LAMBDA_MEMORY_MB} MB is not justified by measurement")
        if resource_type == "AWS::Lambda::Url" and resource["Properties"].get("AuthType") != "AWS_IAM":
            # A public (NONE) URL is accepted only as a declared interim mode with flood
            # detection: an alarm on the function's invocations must exist in the template.
            invocation_alarms = [r for r in template.get("Resources", {}).values()
                                 if r["Type"] == "AWS::CloudWatch::Alarm"
                                 and r["Properties"].get("Namespace") == "AWS/Lambda"
                                 and r["Properties"].get("MetricName") == "Invocations"]
            if not invocation_alarms:
                violations.append(f"{logical_id}: a public function URL needs an AWS_IAM auth type, or an "
                                  "invocation alarm in the same template")
        if resource_type == "AWS::Lambda::EventSourceMapping":
            scaling = resource["Properties"].get("ScalingConfig", {}).get("MaximumConcurrency")
            if scaling is None:
                violations.append(f"{logical_id}: event-source mappings must set ScalingConfig.MaximumConcurrency")
        if resource_type == "AWS::CloudFront::Distribution":
            config = resource["Properties"]["DistributionConfig"]
            behaviors = [config.get("DefaultCacheBehavior", {}), *config.get("CacheBehaviors", [])]
            if "Logging" in config:
                violations.append(f"{logical_id}: standard logs to S3 add storage/request charges")
            if "WebACLId" in config:
                violations.append(f"{logical_id}: AWS WAF web ACLs bill monthly on pay-as-you-go")
            if any(b.get("LambdaFunctionAssociations") for b in behaviors):
                violations.append(f"{logical_id}: Lambda@Edge invocations are billed")
            if any(b.get("RealtimeLogConfigArn") for b in behaviors):
                violations.append(f"{logical_id}: real-time logs bill per line (Kinesis)")
            if any(o.get("OriginShield", {}).get("Enabled") for o in config.get("Origins", [])):
                violations.append(f"{logical_id}: Origin Shield is billed per request")
            if any(b.get("ViewerProtocolPolicy") == "allow-all" for b in behaviors):
                violations.append(f"{logical_id}: plain HTTP must not be served")
    return violations


def count_alarms(template: dict[str, Any]) -> int:
    return sum(1 for r in template.get("Resources", {}).values() if r["Type"] == "AWS::CloudWatch::Alarm")


def stack_status(cfn, name: str) -> str | None:
    from botocore.exceptions import ClientError
    try:
        return cfn.describe_stacks(StackName=name)["Stacks"][0]["StackStatus"]
    except ClientError as exc:
        if "does not exist" in str(exc):
            return None
        raise


def stack_outputs(cfn, name: str) -> dict[str, str]:
    stack = cfn.describe_stacks(StackName=name)["Stacks"][0]
    return {output["OutputKey"]: output["OutputValue"] for output in stack.get("Outputs", [])}


def stack_resources(cfn, name: str) -> list[dict[str, str]]:
    paginator = cfn.get_paginator("list_stack_resources")
    return [r for page in paginator.paginate(StackName=name) for r in page["StackResourceSummaries"]]


def plan_stack(cfn, name: str, template_path: Path, parameters: dict[str, str],
               tags: dict[str, str], capabilities: list[str] | None = None) -> list[dict[str, str]]:
    """Describe what deploy_stack would change, without changing anything.

    Creates a change set, reads it, and deletes it. Change sets are free and do
    not touch resources. Returns [] when the stack is unchanged.
    """
    template = load_template(template_path)
    violations = cost_guard_violations(template)
    if violations:
        raise RuntimeError(f"cost guard refused {template_path.name}: {violations}")
    status = stack_status(cfn, name)
    if status is None:
        return [{"stack": name, "action": "CreateStack", "resource": "(entire stack)", "type": "", "replacement": ""}]
    change_set_name = f"{name}-plan-{int(time.time())}"
    cfn.create_change_set(
        StackName=name, ChangeSetName=change_set_name, ChangeSetType="UPDATE",
        TemplateBody=template_path.read_text(encoding="utf-8"),
        Parameters=[{"ParameterKey": k, "ParameterValue": str(v)} for k, v in parameters.items()],
        Tags=[{"Key": k, "Value": v} for k, v in tags.items()], Capabilities=capabilities or [],
    )
    try:
        cfn.get_waiter("change_set_create_complete").wait(
            StackName=name, ChangeSetName=change_set_name, WaiterConfig={"Delay": 5, "MaxAttempts": 60})
        changes = cfn.describe_change_set(StackName=name, ChangeSetName=change_set_name)["Changes"]
    except Exception:
        reason = cfn.describe_change_set(StackName=name, ChangeSetName=change_set_name).get("StatusReason", "")
        if "didn't contain changes" in reason or "No updates are to be performed" in reason:
            changes = []
        else:
            raise RuntimeError(f"plan for {name} failed: {reason}")
    finally:
        cfn.delete_change_set(StackName=name, ChangeSetName=change_set_name)
    return [{"stack": name, "action": c["ResourceChange"]["Action"],
             "resource": c["ResourceChange"]["LogicalResourceId"], "type": c["ResourceChange"]["ResourceType"],
             "replacement": str(c["ResourceChange"].get("Replacement", ""))} for c in changes]


def deploy_stack(cfn, name: str, template_path: Path, parameters: dict[str, str],
                 tags: dict[str, str], capabilities: list[str] | None = None) -> list[str]:
    """Create or update a stack through a change set. Returns a change summary."""
    template = load_template(template_path)
    violations = cost_guard_violations(template)
    if violations:
        raise RuntimeError(f"cost guard refused {template_path.name}: {violations}")

    status = stack_status(cfn, name)
    if status == "ROLLBACK_COMPLETE":
        raise RuntimeError(f"{name} is ROLLBACK_COMPLETE; inspect events, then delete it before redeploying")
    change_set_type = "CREATE" if status is None else "UPDATE"
    change_set_name = f"{name}-{int(time.time())}"
    cfn.create_change_set(
        StackName=name,
        ChangeSetName=change_set_name,
        ChangeSetType=change_set_type,
        TemplateBody=template_path.read_text(encoding="utf-8"),
        Parameters=[{"ParameterKey": k, "ParameterValue": str(v)} for k, v in parameters.items()],
        Tags=[{"Key": k, "Value": v} for k, v in tags.items()],
        Capabilities=capabilities or [],
    )
    waiter = cfn.get_waiter("change_set_create_complete")
    try:
        waiter.wait(StackName=name, ChangeSetName=change_set_name,
                    WaiterConfig={"Delay": 5, "MaxAttempts": 60})
    except Exception:
        description = cfn.describe_change_set(StackName=name, ChangeSetName=change_set_name)
        reason = description.get("StatusReason", "")
        if "didn't contain changes" in reason or "No updates are to be performed" in reason:
            cfn.delete_change_set(StackName=name, ChangeSetName=change_set_name)
            logger.info("stack unchanged", extra={"stack": name})
            return [f"{name}: no changes"]
        raise RuntimeError(f"change set for {name} failed: {reason}")

    changes = cfn.describe_change_set(StackName=name, ChangeSetName=change_set_name)["Changes"]
    summary = [
        f"{name}: {c['ResourceChange']['Action']} {c['ResourceChange']['LogicalResourceId']} "
        f"({c['ResourceChange']['ResourceType']})"
        + (f" replacement={c['ResourceChange'].get('Replacement')}" if c['ResourceChange']['Action'] == "Modify" else "")
        for c in changes
    ]
    for line in summary:
        logger.info(line)
    cfn.execute_change_set(StackName=name, ChangeSetName=change_set_name)
    waiter_name = "stack_create_complete" if change_set_type == "CREATE" else "stack_update_complete"
    try:
        cfn.get_waiter(waiter_name).wait(StackName=name, WaiterConfig={"Delay": 10, "MaxAttempts": 120})
    except Exception as exc:
        events = cfn.describe_stack_events(StackName=name)["StackEvents"][:15]
        failed = [f"{e['LogicalResourceId']}: {e.get('ResourceStatusReason', '')}"
                  for e in events if "FAILED" in e["ResourceStatus"]]
        raise RuntimeError(f"{name} deployment failed: {failed}") from exc
    return summary
