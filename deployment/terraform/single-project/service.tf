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

# Private, IAM-authenticated Cloud Run v2 service.
# Unauthenticated public invoker bindings are intentionally omitted; invocation
# requires an IAM-authorized principal (such as the GitHub WIF invoker SA).
resource "google_cloud_run_v2_service" "agent" {
  name                = var.service_name
  location            = var.region
  project             = var.project_id
  deletion_protection = false
  ingress             = "INGRESS_TRAFFIC_ALL"

  labels = {
    "created-by" = "agents-cli"
    "app"        = "nhl-pregame-blurb-agent"
  }

  template {
    service_account                  = google_service_account.runtime_sa.email
    max_instance_request_concurrency = 8
    session_affinity                 = true

    scaling {
      min_instance_count = var.min_instances
      max_instance_count = var.max_instances
    }

    containers {
      image = var.container_image

      resources {
        limits = {
          cpu    = "1"
          memory = "4Gi"
        }
        startup_cpu_boost = true
      }

      env {
        name = "NHL_AGENT_RUNTIME_CONFIG"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.runtime_config.secret_id
            version = "latest"
          }
        }
      }

      env {
        name  = "GOOGLE_CLOUD_PROJECT"
        value = var.project_id
      }

      env {
        name  = "GOOGLE_CLOUD_LOCATION"
        value = "global"
      }

      env {
        name  = "GOOGLE_CLOUD_AGENT_ENGINE_LOCATION"
        value = var.region
      }

      env {
        name  = "GOOGLE_GENAI_USE_ENTERPRISE"
        value = "true"
      }

      env {
        name  = "GOOGLE_GENAI_USE_VERTEXAI"
        value = "true"
      }

      env {
        name  = "AGENT_ENGINE_SESSION_NAME"
        value = var.service_name
      }

      env {
        name  = "FAST_MODEL"
        value = var.fast_model
      }

      env {
        name  = "REASONING_MODEL"
        value = var.reasoning_model
      }

      env {
        name  = "ENABLE_CLOUD_DLP"
        value = tostring(var.enable_cloud_dlp)
      }

      env {
        name  = "ENABLE_MODEL_ARMOR"
        value = tostring(var.enable_model_armor)
      }

      env {
        name  = "MODEL_ARMOR_LOCATION"
        value = var.region
      }

      env {
        name  = "MODEL_ARMOR_TEMPLATE_ID"
        value = var.enable_model_armor ? var.model_armor_template_id : ""
      }

      env {
        name  = "ENABLE_GCP_TRACE"
        value = "true"
      }

      env {
        name  = "RUNTIME_CONFIG_SECRET_NAME"
        value = var.runtime_secret_id
      }

      env {
        name  = "LOGS_BUCKET_NAME"
        value = google_storage_bucket.logs_data_bucket.name
      }

      env {
        name  = "OTEL_SERVICE_NAME"
        value = var.service_name
      }

      env {
        name  = "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"
        value = "NO_CONTENT"
      }

      env {
        name  = "ADK_CAPTURE_MESSAGE_CONTENT_IN_SPANS"
        value = "false"
      }
    }
  }

  traffic {
    type    = "TRAFFIC_TARGET_ALLOCATION_TYPE_LATEST"
    percent = 100
  }

  # Image rollouts and client metadata are managed by `agents-cli deploy`.
  lifecycle {
    ignore_changes = [
      template[0].containers[0].image,
      client,
      client_version,
    ]
  }

  depends_on = [
    google_project_service.services,
    google_project_iam_member.runtime_sa_roles,
    google_secret_manager_secret_iam_member.runtime_secret_accessor,
    google_model_armor_template.guardrail,
  ]
}
