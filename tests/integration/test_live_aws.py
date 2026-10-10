"""Live integration tests against the deployed stack (opt-in, read-mostly).

    F1CAP_LIVE_TESTS=1 python -m pytest -m live

Cost: a few dozen S3 GET/HEAD/LIST requests, a few DynamoDB reads within the free
tier, two Lambda invocations within the free tier. Nothing is written to S3.
"""

from __future__ import annotations

import csv
import io
import json

import pytest

pytestmark = pytest.mark.live


@pytest.fixture(scope="module")
def env():
    from _common import Names, load_config
    from etl.aws import client
    from etl.storage import S3Storage

    config = load_config()
    names = Names(config)
    return {
        "names": names,
        "storage": S3Storage(names.bucket, client("s3", names.region)),
        "ddb": client("dynamodb", names.region),
        "lambda": client("lambda", names.region),
        "cfn": client("cloudformation", names.region),
    }


def test_all_stacks_complete(env):
    for stack in env["names"].stacks.values():
        status = env["cfn"].describe_stacks(StackName=stack)["Stacks"][0]["StackStatus"]
        assert status in {"CREATE_COMPLETE", "UPDATE_COMPLETE"}, (stack, status)


def test_every_raw_manifest_has_succeeded_status_and_outputs(env):
    from etl import lake
    from etl.schemas import CURATED_SCHEMAS
    from etl.status import DynamoStatusStore

    storage, names = env["storage"], env["names"]
    manifests = [k for k in storage.list_keys("raw/2025/") if lake.parse_manifest_key(k)]
    assert len(manifests) == 24
    curated = set(storage.list_keys("curated/2025/"))
    store = DynamoStatusStore(names.status_table, env["ddb"])
    for key in manifests:
        manifest = lake.Manifest.from_json(storage.get(key))
        item = store.get(manifest.dataset_id)
        assert item and item["status"] == "SUCCEEDED", manifest.dataset_id
        assert item["input_fingerprint"] == manifest.fingerprint()
        for dataset in CURATED_SCHEMAS:
            assert lake.curated_key(2025, dataset, manifest.race_id) in curated


def test_curated_schema_and_grain_in_s3(env):
    from etl.schemas import CURATED_SCHEMAS
    rows = list(csv.DictReader(io.StringIO(
        env["storage"].get("curated/2025/race_results/race_id=abu_dhabi/data.csv").decode())))
    assert tuple(rows[0]) == CURATED_SCHEMAS["race_results"]
    assert len({r["driver"] for r in rows}) == len(rows) == 20


def test_duplicate_invocation_is_idempotent(env):
    response = env["lambda"].invoke(
        FunctionName=env["names"].etl_function, InvocationType="RequestResponse",
        Payload=json.dumps({"manifest_keys": ["raw/2025/monaco/_manifest.json"]}).encode())
    payload = json.loads(response["Payload"].read())
    assert "FunctionError" not in response
    assert payload["processed"][0]["reason"] == "duplicate"


def test_non_manifest_event_is_ignored(env):
    event = {"Records": [{"s3": {"bucket": {"name": env["names"].bucket},
                                 "object": {"key": "curated/2025/race_results/race_id=monaco/data.csv"}}}]}
    response = env["lambda"].invoke(FunctionName=env["names"].etl_function, InvocationType="RequestResponse",
                                    Payload=json.dumps(event).encode())
    assert json.loads(response["Payload"].read()) == {"processed": [], "failed": []}


def test_lambda_cannot_write_raw_zone(env):
    from etl.aws import client
    names = env["names"]
    role = env["lambda"].get_function_configuration(FunctionName=names.etl_function)["Role"]
    result = client("iam").simulate_principal_policy(
        PolicySourceArn=role, ActionNames=["s3:PutObject"],
        ResourceArns=[f"arn:aws:s3:::{names.bucket}/raw/2025/x/laps.csv"])["EvaluationResults"][0]
    assert result["EvalDecision"] != "allowed"
