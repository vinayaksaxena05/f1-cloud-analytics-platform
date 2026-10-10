"""Race-level ETL for the F1 Cloud Analytics Platform.

Everything in this package except ``telemetry`` uses only the standard library
(plus boto3, which the Lambda runtime provides) so the same code runs locally and
inside a lightweight Lambda deployment package.
"""
