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

# Secret Manager container ONLY.
# Secret versions are intentionally NOT managed in Terraform or stored in git.
# Populate secret versions out-of-band before Cloud Run mounts "latest":
#   printf '%s' '{"default_team_abbrev":"WSH"}' | \
#     gcloud secrets versions add nhl-pregame-blurb-config \
#       --data-file=- --project=<YOUR_GCP_PROJECT_ID>
resource "google_secret_manager_secret" "runtime_config" {
  project   = var.project_id
  secret_id = var.runtime_secret_id

  labels = {
    app        = "nhl-pregame-blurb-agent"
    managed-by = "terraform"
  }

  replication {
    auto {}
  }

  depends_on = [google_project_service.services]
}
