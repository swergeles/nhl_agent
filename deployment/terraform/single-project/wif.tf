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

# Workload Identity Federation pool for keyless GitHub Actions OIDC auth.
resource "google_iam_workload_identity_pool" "github" {
  project                   = var.project_id
  workload_identity_pool_id = var.wif_pool_id
  display_name              = "NHL Agent GitHub Actions Pool"
  description               = "Workload Identity Pool restricting OIDC auth to the NHL Pre-Game Blurb Agent GitHub repository."

  depends_on = [google_project_service.services]
}

resource "google_iam_workload_identity_pool_provider" "github" {
  project                            = var.project_id
  workload_identity_pool_id          = google_iam_workload_identity_pool.github.workload_identity_pool_id
  workload_identity_pool_provider_id = var.wif_provider_id
  display_name                       = "GitHub Actions OIDC Provider"
  description                        = "OIDC provider scoped strictly to var.github_repository."

  attribute_mapping = {
    "google.subject"             = "assertion.sub"
    "attribute.actor"            = "assertion.actor"
    "attribute.repository"       = "assertion.repository"
    "attribute.repository_owner" = "assertion.repository_owner"
  }

  attribute_condition = "attribute.repository == '${var.github_repository}'"

  oidc {
    issuer_uri = "https://token.actions.githubusercontent.com"
  }
}

# Dedicated invoker service account impersonated by GitHub Actions workflows.
resource "google_service_account" "github_invoker" {
  project      = var.project_id
  account_id   = var.github_invoker_sa_id
  display_name = "NHL Pre-Game Blurb GitHub Actions Invoker"

  depends_on = [google_project_service.services]
}

# Allow ONLY the configured GitHub repository to impersonate github_invoker.
resource "google_service_account_iam_member" "github_wif_user" {
  service_account_id = google_service_account.github_invoker.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github.name}/attribute.repository/${var.github_repository}"
}

# Grant roles/run.invoker ONLY to the dedicated GitHub invoker service account.
resource "google_cloud_run_v2_service_iam_member" "github_invoker" {
  project  = var.project_id
  location = google_cloud_run_v2_service.agent.location
  name     = google_cloud_run_v2_service.agent.name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.github_invoker.email}"
}
