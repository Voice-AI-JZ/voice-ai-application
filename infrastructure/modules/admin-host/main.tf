# An EC2 instance inside the VPC, reachable only through AWS Systems Manager Session Manager (no SSH, no inbound
# rules, no public IP). Two uses, deployed as separate instances with separate roles:
#   purpose = "admin"   operators: kubectl/helm/argocd against the private EKS endpoint (port-forward to Argo CD),
#                       psql for scripts/db-bootstrap.sh
#   purpose = "runner"  GitHub Actions self-hosted runner for jobs that must reach the private API (platform layer,
#                       deployment verification). Its instance role has SSM only: jobs assume their own OIDC roles.

data "aws_partition" "current" {}

data "aws_ssm_parameter" "al2023" {
  name = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64"
}

locals {
  name = "${var.name}-${var.purpose}"
}

data "aws_iam_policy_document" "ec2_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ec2.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "this" {
  name               = local.name
  assume_role_policy = data.aws_iam_policy_document.ec2_trust.json
  tags               = var.tags
}

resource "aws_iam_role_policy_attachment" "ssm" {
  role       = aws_iam_role.this.name
  policy_arn = "arn:${data.aws_partition.current.partition}:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

resource "aws_iam_role_policy" "extra" {
  count  = var.extra_policy_json == null ? 0 : 1
  name   = "${local.name}-extra"
  role   = aws_iam_role.this.id
  policy = var.extra_policy_json
}

resource "aws_iam_instance_profile" "this" {
  name = local.name
  role = aws_iam_role.this.name
  tags = var.tags
}

resource "aws_security_group" "this" {
  name_prefix = "${local.name}-"
  description = "${local.name}: no inbound; HTTPS out, Postgres/Redis to the database subnets"
  vpc_id      = var.vpc_id
  tags        = merge(var.tags, { Name = local.name })

  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_vpc_security_group_egress_rule" "https" {
  security_group_id = aws_security_group.this.id
  description       = "HTTPS: SSM, EKS API, AWS APIs, GitHub, package repositories"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_vpc_security_group_egress_rule" "data" {
  for_each          = var.purpose == "admin" ? toset(var.database_subnet_cidrs) : toset([])
  security_group_id = aws_security_group.this.id
  description       = "Postgres to the database subnets (db-bootstrap)"
  ip_protocol       = "tcp"
  from_port         = 5432
  to_port           = 5432
  cidr_ipv4         = each.value
}

resource "aws_vpc_security_group_egress_rule" "dns" {
  security_group_id = aws_security_group.this.id
  description       = "DNS (VPC resolver)"
  ip_protocol       = "udp"
  from_port         = 53
  to_port           = 53
  cidr_ipv4         = var.vpc_cidr
}

resource "aws_instance" "this" {
  ami                         = data.aws_ssm_parameter.al2023.insecure_value
  instance_type               = var.instance_type
  subnet_id                   = var.subnet_id
  vpc_security_group_ids      = [aws_security_group.this.id]
  iam_instance_profile        = aws_iam_instance_profile.this.name
  associate_public_ip_address = false
  monitoring                  = true
  ebs_optimized               = true

  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
  }

  root_block_device {
    volume_size = var.disk_size_gb
    volume_type = "gp3"
    encrypted   = true
  }

  user_data = templatefile("${path.module}/user_data.sh.tftpl", {
    purpose            = var.purpose
    kubectl_version    = var.kubectl_version
    helm_version       = var.helm_version
    terraform_version  = var.terraform_version
    install_postgresql = var.purpose == "admin"
  })
  user_data_replace_on_change = false

  tags = merge(var.tags, { Name = local.name })

  lifecycle {
    ignore_changes = [ami] # patch through SSM Patch Manager or a deliberate replacement, not on every AMI release
  }
}
