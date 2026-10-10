"""APEX local read API: serves the deployed platform's data to the APEX frontend.

Runs on the user's machine only (127.0.0.1). It reads the already-deployed AWS
resources with the AWS CLI's configured credentials (never sent to the browser)
and the local telemetry dataset. It creates no AWS resources.
"""
