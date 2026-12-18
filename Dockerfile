# Container image for the credit warning monitor on AWS Lambda.
#
# Build on Windows / Git Bash:
#   docker build --platform linux/amd64 --provenance=false --sbom=false -t credit-monitor .
#
# --platform: Lambda runs x86_64 here, so build for that.
# --provenance / --sbom: newer Docker adds attestation records that Lambda
#   rejects ("image manifest ... media type is not supported").

# AWS's official Lambda image: Amazon Linux 2023, Python 3.13 (the same version as
# the local .venv, so tests on the PC cover what runs in the cloud), Lambda runtime client
FROM public.ecr.aws/lambda/python:3.13

# Dependencies first: Docker caches this layer, so code-only changes rebuild in seconds
COPY requirements-lambda.txt ${LAMBDA_TASK_ROOT}/
RUN pip install --no-cache-dir -r ${LAMBDA_TASK_ROOT}/requirements-lambda.txt

COPY credit_warning_monitor.py lambda_handler.py history.py alerts.py ${LAMBDA_TASK_ROOT}/

# module.function that Lambda calls on each run
CMD ["lambda_handler.handler"]
