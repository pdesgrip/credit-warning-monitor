#!/usr/bin/env bash
# Build the container image, push it to ECR, and deploy the stack from template.yaml.
#
#   ./deploy.sh prod you@example.com   # the live stack: schedule on, email alerts
#   ./deploy.sh test                    # a throwaway copy: schedule off, no email
#
# Remove a stack (its S3 bucket is kept on purpose, see template.yaml):
#   aws cloudformation delete-stack --stack-name credit-monitor-test
#
# Needs: Docker Desktop running, `aws login` done, all changes committed.
set -euo pipefail
export MSYS_NO_PATHCONV=1      # Git Bash: don't rewrite names that start with "/"

ENV="${1:?usage: ./deploy.sh prod|test [alert email]}"
EMAIL="${2:-}"
REGION=eu-west-1
STACK="credit-monitor-$ENV"

case "$ENV" in
  prod) SCHEDULE=ENABLED;  DATABASE=credit_monitor ;;
  test) SCHEDULE=DISABLED; DATABASE=credit_monitor_test ;;
  *) echo "first argument must be prod or test" >&2; exit 1 ;;
esac
if [ "$ENV" = prod ] && [ -z "$EMAIL" ]; then
  echo "prod needs the alert email as second argument (leaving it out would remove the subscription)" >&2
  exit 1
fi
if [ -n "$(git status --porcelain)" ]; then
  echo "commit your changes first: the image tag records the commit it was built from" >&2
  exit 1
fi

ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
REGISTRY="$ACCOUNT.dkr.ecr.$REGION.amazonaws.com"
IMAGE="$REGISTRY/credit-monitor:$(git rev-parse --short HEAD)"

echo "== build $IMAGE"
docker build --platform linux/amd64 --provenance=false --sbom=false -t "$IMAGE" .

echo "== push"
# Log in with a throwaway Docker config folder. The ECR token is too long for
# Windows Credential Manager ("The stub received bad data"), and Docker Desktop
# keeps switching ~/.docker/config.json back to it; this way the token never
# goes there, and the folder is deleted when the script ends, however it ends.
export DOCKER_HOST="$(docker context inspect --format '{{.Endpoints.docker.Host}}')"
LOGIN_DIR="$(mktemp -d)"
trap 'rm -rf "$LOGIN_DIR"' EXIT
echo '{}' > "$LOGIN_DIR/config.json"
export DOCKER_CONFIG="$(cygpath -w "$LOGIN_DIR" 2>/dev/null || echo "$LOGIN_DIR")"
aws ecr get-login-password --region "$REGION" | docker login --username AWS --password-stdin "$REGISTRY"
docker push "$IMAGE"

echo "== deploy $STACK"
aws cloudformation deploy --region "$REGION" --stack-name "$STACK" \
  --template-file template.yaml \
  --capabilities CAPABILITY_IAM CAPABILITY_AUTO_EXPAND \
  --no-fail-on-empty-changeset \
  --parameter-overrides "ImageUri=$IMAGE" "AlertEmail=$EMAIL" "ScheduleState=$SCHEDULE" "GlueDatabase=$DATABASE"

aws cloudformation describe-stacks --region "$REGION" --stack-name "$STACK" \
  --query "Stacks[0].Outputs[].[OutputKey,OutputValue]" --output table
