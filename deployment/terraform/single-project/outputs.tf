# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

output "cloud_run_service_url" {
  description = "Authenticated Cloud Run v2 service URL."
  value       = google_cloud_run_v2_service.agent.uri
}

output "cloud_run_service_name" {
  description = "Cloud Run v2 service name."
  value       = google_cloud_run_v2_service.agent.name
}

output "runtime_service_account_email" {
  description = "Dedicated least-privilege Cloud Run runtime service account email."
  value       = google_service_account.runtime_sa.email
}

output "github_invoker_service_account_email" {
  description = "GitHub Actions OIDC invoker service account email."
  value       = google_service_account.github_invoker.email
}

output "workload_identity_provider_name" {
  description = "Full Workload Identity Provider resource name for google-github-actions/auth."
  value       = google_iam_workload_identity_pool_provider.github.name
}

output "artifact_registry_repository" {
  description = "Artifact Registry Docker repository resource ID."
  value       = google_artifact_registry_repository.agent_repo.id
}

output "runtime_secret_id" {
  description = "Secret Manager secret container ID for runtime configuration."
  value       = google_secret_manager_secret.runtime_config.secret_id
}

output "logs_bucket_name" {
  description = "Dedicated GCS bucket for application logs and artifacts."
  value       = google_storage_bucket.logs_data_bucket.name
}

output "model_armor_template_name" {
  description = "Regional Model Armor template resource name when enabled, else empty string."
  value       = var.enable_model_armor ? google_model_armor_template.guardrail[0].name : ""
}
