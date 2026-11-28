resource "oci_core_vcn" "main" {
  compartment_id = var.compartment_ocid
  cidr_blocks    = [var.vcn_cidr]
  display_name   = "vcn-${local.prefix}"
  dns_label      = "argus"
  freeform_tags  = local.tags
}

resource "oci_core_internet_gateway" "igw" {
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.main.id
  display_name   = "igw-${local.prefix}"
}

resource "oci_core_nat_gateway" "nat" {
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.main.id
  display_name   = "nat-${local.prefix}"
}

data "oci_core_services" "all" {
  filter {
    name   = "name"
    values = ["All .* Services In Oracle Services Network"]
    regex  = true
  }
}

resource "oci_core_service_gateway" "sgw" {
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.main.id
  display_name   = "sgw-${local.prefix}"
  services {
    service_id = data.oci_core_services.all.services[0].id
  }
}

resource "oci_core_route_table" "public" {
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.main.id
  display_name   = "rt-public"
  route_rules {
    destination       = "0.0.0.0/0"
    network_entity_id = oci_core_internet_gateway.igw.id
  }
}

resource "oci_core_route_table" "private" {
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.main.id
  display_name   = "rt-private"
  route_rules {
    destination       = "0.0.0.0/0"
    network_entity_id = oci_core_nat_gateway.nat.id
  }
  route_rules {
    destination       = data.oci_core_services.all.services[0].cidr_block
    destination_type  = "SERVICE_CIDR_BLOCK"
    network_entity_id = oci_core_service_gateway.sgw.id
  }
}

locals {
  subnets = {
    lb    = { cidr = cidrsubnet(var.vcn_cidr, 8, 0), public = true }
    api   = { cidr = cidrsubnet(var.vcn_cidr, 8, 1), public = false }
    nodes = { cidr = cidrsubnet(var.vcn_cidr, 6, 1), public = false }
    pods  = { cidr = cidrsubnet(var.vcn_cidr, 4, 1), public = false }
    data  = { cidr = cidrsubnet(var.vcn_cidr, 8, 2), public = false }
  }
}

resource "oci_core_subnet" "main" {
  for_each                   = local.subnets
  compartment_id             = var.compartment_ocid
  vcn_id                     = oci_core_vcn.main.id
  cidr_block                 = each.value.cidr
  display_name               = "snet-${each.key}"
  dns_label                  = each.key
  prohibit_public_ip_on_vnic = !each.value.public
  route_table_id             = each.value.public ? oci_core_route_table.public.id : oci_core_route_table.private.id
  freeform_tags              = local.tags
}

# --- network security groups ---

resource "oci_core_network_security_group" "nsg" {
  for_each       = toset(["k8s-api", "nodes", "lb", "data"])
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.main.id
  display_name   = "nsg-${local.prefix}-${each.key}"
}

resource "oci_core_network_security_group_security_rule" "k8s_api_admin" {
  for_each                  = toset(var.admin_cidrs)
  network_security_group_id = oci_core_network_security_group.nsg["k8s-api"].id
  direction                 = "INGRESS"
  protocol                  = "6"
  source                    = each.value
  source_type               = "CIDR_BLOCK"
  tcp_options {
    destination_port_range {
      min = 6443
      max = 6443
    }
  }
}

resource "oci_core_network_security_group_security_rule" "k8s_api_from_vcn" {
  network_security_group_id = oci_core_network_security_group.nsg["k8s-api"].id
  direction                 = "INGRESS"
  protocol                  = "6"
  source                    = var.vcn_cidr
  source_type               = "CIDR_BLOCK"
  tcp_options {
    destination_port_range {
      min = 6443
      max = 12250
    }
  }
}

resource "oci_core_network_security_group_security_rule" "lb_https" {
  for_each                  = toset(["80", "443"])
  network_security_group_id = oci_core_network_security_group.nsg["lb"].id
  direction                 = "INGRESS"
  protocol                  = "6"
  source                    = "0.0.0.0/0"
  source_type               = "CIDR_BLOCK"
  tcp_options {
    destination_port_range {
      min = tonumber(each.value)
      max = tonumber(each.value)
    }
  }
}

resource "oci_core_network_security_group_security_rule" "nodes_from_vcn" {
  network_security_group_id = oci_core_network_security_group.nsg["nodes"].id
  direction                 = "INGRESS"
  protocol                  = "all"
  source                    = var.vcn_cidr
  source_type               = "CIDR_BLOCK"
}

resource "oci_core_network_security_group_security_rule" "data_from_cluster" {
  for_each                  = { postgres = 5432, redis = 6379 }
  network_security_group_id = oci_core_network_security_group.nsg["data"].id
  direction                 = "INGRESS"
  protocol                  = "6"
  source                    = local.subnets["pods"].cidr
  source_type               = "CIDR_BLOCK"
  tcp_options {
    destination_port_range {
      min = each.value
      max = each.value
    }
  }
}

resource "oci_core_network_security_group_security_rule" "egress_all" {
  for_each                  = toset(["k8s-api", "nodes", "lb"])
  network_security_group_id = oci_core_network_security_group.nsg[each.value].id
  direction                 = "EGRESS"
  protocol                  = "all"
  destination               = "0.0.0.0/0"
  destination_type          = "CIDR_BLOCK"
}
