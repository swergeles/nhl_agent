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

locals {
  runtime_sa_roles = toset([
    "roles/aiplatform.user",
    "roles/aiplatform.sessionUser",
    "roles/logging.logWriter",
    "roles/cloudtrace.agent",
    "roles/monitoring.metricWriter",
    "roles/dlp.user",
    "roles/serviceusage.serviceUsageConsumer",
  ])
}

# Dedicated least-privilege runtime service account for Cloud Run.
resource "google_service_account" "runtime_sa" {
  account_id   = var.runtime_sa_id
  display_name = "NHL Pre-Game Blurb Agent Runtime Service Account"
  project      = var.project_id

  depends_on = [google_project_service.services]
}

# Minimal project-level runtime roles.
resource "google_project_iam_member" "runtime_sa_roles" {
  for_each = local.runtime_sa_roles

  project = var.project_id
  role    = each.value
  member  = "serviceAccount:${google_service_account.runtime_sa.email}"

  depends_on = [google_project_service.services]
}

# Optional Model Armor caller role when Model Armor is enabled.
resource "google_project_iam_member" "runtime_sa_model_armor" {
  count = var.enable_model_armor ? 1 : 0

  project = var.project_id
  role    = "roles/modelarmor.user"
  member  = "serviceAccount:${google_service_account.runtime_sa.email}"

  depends_on = [google_project_service.model_armor]
}

# Secret-scoped accessor role ONLY on the dedicated runtime config secret (never project-wide).
resource "google_secret_manager_secret_iam_member" "runtime_secret_accessor" {
  project   = var.project_id
  secret_id = google_secret_manager_secret.runtime_config.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.runtime_sa.email}"

  depends_on = [google_secret_manager_secret.runtime_config]
}

# Bucket-scoped object access ONLY on the dedicated logs/artifacts bucket (never project-wide storage.admin).
resource "google_storage_bucket_iam_member" "runtime_logs_bucket_writer" {
  bucket = google_storage_bucket.logs_data_bucket.name
  role   = "roles/storage.objectAdmin"
  member = "serviceAccount:${google_service_account.runtime_sa.email}"
}
