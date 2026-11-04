# Both experimental environments from one root module, so that `terraform apply`
# brings them up identically and `terraform destroy` removes every billable resource.
terraform {
  required_version = ">= 1.6"
  required_providers {
    aws = { source = "hashicorp/aws", version = "~> 5.70" }
  }
}

provider "aws" {
  region = var.region
  default_tags {
    tags = { project = "bsc-thesis-self-healing", owner = "yao-junxian" }
  }
}

variable "region" {
  type    = string
  default = "eu-north-1"
}

variable "image_uri" {
  description = "Initial (known-good) image, e.g. <acct>.dkr.ecr.eu-north-1.amazonaws.com/catalogue-service:baseline"
  type        = string
}

variable "memory_mb" {
  description = "Memory for both targets; kept equal so the comparison is fair"
  type        = number
  default     = 512
}

resource "aws_ecr_repository" "app" {
  name                 = "catalogue-service"
  image_tag_mutability = "IMMUTABLE"
  force_delete         = true
  image_scanning_configuration { scan_on_push = false } # Trivy in CI is the scanning gate
}

resource "aws_s3_bucket" "kb" {
  bucket_prefix = "thesis-controller-kb-"
  force_destroy = true
}

module "lambda" {
  source    = "./modules/lambda"
  name      = "catalogue-service"
  image_uri = var.image_uri
  memory_mb = var.memory_mb
}

module "ecs" {
  source    = "./modules/ecs"
  name      = "catalogue-service"
  image_uri = var.image_uri
  memory_mb = var.memory_mb
  region    = var.region
}

output "lambda_url"       { value = module.lambda.url }
output "lambda_log_group" { value = module.lambda.log_group }
output "ecs_url"          { value = module.ecs.url }
output "ecs_log_group"    { value = module.ecs.log_group }
output "kb_bucket"        { value = aws_s3_bucket.kb.bucket }
