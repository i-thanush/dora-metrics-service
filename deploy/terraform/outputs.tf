output "url" {
  description = "Public URL of the service."
  value       = "http://${aws_lb.this.dns_name}"
}

output "ecr_repository_url" {
  description = "Push images here, then set image_tag."
  value       = aws_ecr_repository.this.repository_url
}
