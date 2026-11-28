terraform {
  required_version = ">= 1.6"
  required_providers {
    oci    = { source = "oracle/oci", version = ">= 6.0, < 10.0" }
    random = { source = "hashicorp/random", version = "~> 3.6" }
    helm   = { source = "hashicorp/helm", version = "~> 2.16" }
  }
  # OCI Object Storage via its S3-compatible endpoint, or any other backend:
  #   terraform init -backend-config=backend.hcl
  backend "s3" {}
}

provider "oci" {
  region = var.region
}

data "oci_identity_availability_domains" "ads" {
  compartment_id = var.tenancy_ocid
}

data "oci_objectstorage_namespace" "ns" {
  compartment_id = var.compartment_ocid
}

locals {
  prefix = "${var.name}-${var.environment}"
  prod   = var.environment == "prod"
  ads    = data.oci_identity_availability_domains.ads.availability_domains[*].name
  tags = {
    project     = "argus-ai"
    environment = var.environment
    managed_by  = "terraform"
  }
}
