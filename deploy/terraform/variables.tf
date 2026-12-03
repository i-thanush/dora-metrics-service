variable "aws_region" {
  description = "AWS region to deploy into."
  type        = string
  default     = "us-east-1"
}

variable "name" {
  description = "Name used for all resources."
  type        = string
  default     = "dora-metrics"
}

variable "image_tag" {
  description = "Tag of the image in the ECR repository to run (for example a git SHA)."
  type        = string
}

variable "api_keys" {
  description = "Comma-separated API keys accepted on /v1 routes."
  type        = string
  sensitive   = true
}

variable "allowed_cidrs" {
  description = "CIDR blocks allowed to reach the load balancer."
  type        = list(string)
  default     = ["0.0.0.0/0"]
}

variable "anthropic_api_key" {
  description = "Claude API key for /summary. Leave empty to disable summaries."
  type        = string
  default     = ""
  sensitive   = true
}

variable "min_tasks" {
  description = "Minimum number of running tasks."
  type        = number
  default     = 2
}

variable "max_tasks" {
  description = "Maximum number of tasks autoscaling may run."
  type        = number
  default     = 6
}

variable "db_instance_class" {
  description = "RDS instance class."
  type        = string
  default     = "db.t4g.micro"
}

variable "db_multi_az" {
  description = "Run a standby database in a second availability zone."
  type        = bool
  default     = false
}

variable "db_deletion_protection" {
  description = "Protect the database from deletion (also keeps a final snapshot)."
  type        = bool
  default     = false
}
