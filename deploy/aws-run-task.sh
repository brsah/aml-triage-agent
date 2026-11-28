#!/usr/bin/env bash
# Run a one-off Fargate task (migrations, first-run setup) in the private subnets and fail if it
# does not exit 0. Usage, from terraform/aws after `terraform apply`:
#   ../../deploy/aws-run-task.sh <task-definition-arn>
set -euo pipefail

TASK_DEF="${1:?usage: aws-run-task.sh <task-definition-arn>}"
CLUSTER=$(terraform output -raw ecs_cluster)
SUBNETS=$(terraform output -json private_subnets | jq -r 'join(",")')
SG=$(terraform output -raw task_security_group)

ARN=$(aws ecs run-task --cluster "$CLUSTER" --task-definition "$TASK_DEF" --launch-type FARGATE \
  --network-configuration "awsvpcConfiguration={subnets=[$SUBNETS],securityGroups=[$SG],assignPublicIp=DISABLED}" \
  --query 'tasks[0].taskArn' --output text)
test -n "$ARN" && test "$ARN" != "None" || { echo "task did not start: $TASK_DEF"; exit 1; }
echo "started $ARN"

# `aws ecs wait tasks-stopped` gives up after 10 minutes; first-run indexing can take longer.
for _ in $(seq 1 6); do
  aws ecs wait tasks-stopped --cluster "$CLUSTER" --tasks "$ARN" && break
done

read -r STATUS CODE REASON < <(aws ecs describe-tasks --cluster "$CLUSTER" --tasks "$ARN" \
  --query 'tasks[0].[lastStatus, containers[0].exitCode, stoppedReason]' --output text)
echo "status=$STATUS exit=$CODE reason=$REASON"
test "$STATUS" = "STOPPED" && test "$CODE" = "0" || { echo "task failed: $TASK_DEF"; exit 1; }
