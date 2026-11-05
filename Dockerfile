# One image, two targets: ECS Fargate runs uvicorn; Lambda uses the same image
# with the Lambda Runtime Interface Client via the CMD override in Terraform.
FROM public.ecr.aws/lambda/python:3.12 AS base
# The runtime interface emulator is only for local testing and carries a flagged Go stdlib.
RUN rm -f /usr/local/bin/aws-lambda-rie
COPY app/requirements.txt ${LAMBDA_TASK_ROOT}/
RUN pip install --no-cache-dir -r ${LAMBDA_TASK_ROOT}/requirements.txt
COPY app/ ${LAMBDA_TASK_ROOT}/app/

ARG APP_VERSION=dev
ARG FAULT_MODE=none
ENV APP_VERSION=${APP_VERSION} FAULT_MODE=${FAULT_MODE}

# Default: Lambda handler. ECS overrides entryPoint/command (see infra/terraform/modules/ecs).
CMD ["app.main.handler"]
