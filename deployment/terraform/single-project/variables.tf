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

variable "project_id" {
  type        = string
  description = "Google Cloud Project ID for resource deployment."
}

variable "region" {
  type        = string
  description = "Google Cloud region for Cloud Run, Artifact Registry, Agent Engine sessions, and Model Armor."
  default     = "us-central1"
}

variable "service_name" {
  type        = string
  description = "Cloud Run v2 service name."
  default     = "nhl-pregame-blurb-agent"
}

variable "runtime_sa_id" {
  type        = string
  description = "Dedicated least-privilege Cloud Run runtime service account ID."
  default     = "nhl-pregame-blurb-sa"
}

variable "artifact_registry_repo_id" {
  type        = string
  description = "Artifact Registry Docker repository ID."
  default     = "nhl-pregame-blurb-repo"
}

variable "runtime_secret_id" {
  type        = string
  description = "Secret Manager secret container ID for non-hardcoded runtime configuration."
  default     = "nhl-pregame-blurb-config"
}

variable "wif_pool_id" {
  type        = string
  description = "Workload Identity Pool ID for GitHub Actions OIDC authentication."
  default     = "nhl-pregame-blurb-gh-pool"
}

variable "wif_provider_id" {
  type        = string
  description = "Workload Identity Pool Provider ID for GitHub OIDC."
  default     = "github-oidc"
}

variable "github_invoker_sa_id" {
  type        = string
  description = "Service account ID impersonated by GitHub Actions to invoke Cloud Run."
  default     = "nhl-pregame-blurb-gh-invoker"
}

variable "github_repository" {
  type        = string
  description = "GitHub repository (owner/repo) allowed to authenticate via Workload Identity Federation."
  default     = "swergeles/nhl_agent"
}

variable "container_image" {
  type        = string
  description = "Initial placeholder container image for Cloud Run bootstrap; subsequent rollouts are managed by agents-cli deploy."
  default     = "us-docker.pkg.dev/cloudrun/container/hello"
}

variable "min_instances" {
  type        = number
  description = "Minimum Cloud Run instance count (default 0 to scale to zero when idle)."
  default     = 0

  validation {
    condition     = var.min_instances >= 0
    error_message = "min_instances must be 0 or greater."
  }
}

variable "max_instances" {
  type        = number
  description = "Bounded maximum Cloud Run instance count."
  default     = 5

  validation {
    condition     = var.max_instances >= 1 && var.max_instances <= 50
    error_message = "max_instances must be between 1 and 50."
  }
}

variable "fast_model" {
  type        = string
  description = "Fast Gemini model ID used for routing, research, compaction, and judge calls."
  default     = "gemini-4-hydrogen"
}

variable "reasoning_model" {
  type        = string
  description = "Reasoning Gemini model ID used for coordination, blurb writing, and critique."
  default     = "gemini-4-neon"
}

variable "enable_cloud_dlp" {
  type        = bool
  description = "Enable Google Cloud DLP PII redaction in runtime logs and memory consolidation."
  default     = true
}

variable "enable_model_armor" {
  type        = bool
  description = "Enable Model Armor API, IAM role, and regional safety template."
  default     = false
}

variable "model_armor_template_id" {
  type        = string
  description = "Model Armor template ID created in var.region when enable_model_armor is true."
  default     = "nhl-pregame-blurb-guard"
}
