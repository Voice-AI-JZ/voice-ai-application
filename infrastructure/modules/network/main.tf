# VPC for one account's EKS cluster: public subnets (ALBs, NAT gateways), private subnets (EKS nodes and pods),
# database subnets (RDS, ElastiCache; no route to the internet). terraform-aws-modules/vpc does the heavy lifting.

module "vpc" {
  source  = "terraform-aws-modules/vpc/aws"
  version = "6.9.0"

  name = var.name
  cidr = var.cidr
  azs  = var.azs

  public_subnets   = var.public_subnets
  private_subnets  = var.private_subnets
  database_subnets = var.database_subnets

  enable_dns_hostnames = true
  enable_dns_support   = true

  # Production: one NAT gateway per AZ (an AZ outage does not cut the others' egress). Non-prod: one shared NAT
  # gateway (cheaper; if its AZ fails, pods in the other AZs lose internet egress until it recovers).
  enable_nat_gateway     = true
  single_nat_gateway     = var.single_nat_gateway
  one_nat_gateway_per_az = !var.single_nat_gateway

  # Database subnets: own route table, no internet route, a subnet group for RDS.
  create_database_subnet_group           = true
  create_database_subnet_route_table     = true
  create_database_internet_gateway_route = false
  create_database_nat_gateway_route      = false

  # Lock down the default security group and NACL of the VPC (nothing should use them).
  manage_default_security_group  = true
  default_security_group_egress  = []
  default_security_group_ingress = []

  # Subnet discovery for the AWS Load Balancer Controller.
  public_subnet_tags = {
    "kubernetes.io/role/elb" = "1"
  }
  private_subnet_tags = {
    "kubernetes.io/role/internal-elb" = "1"
  }

  enable_flow_log                                 = var.flow_log_retention_days > 0
  create_flow_log_cloudwatch_log_group            = var.flow_log_retention_days > 0
  create_flow_log_cloudwatch_iam_role             = var.flow_log_retention_days > 0
  flow_log_cloudwatch_log_group_retention_in_days = var.flow_log_retention_days
  flow_log_max_aggregation_interval               = 600
  flow_log_traffic_type                           = "REJECT"

  tags = var.tags
}

# Gateway endpoint for S3 (free): document and ECR layer traffic stays off the NAT gateways.
# Interface endpoints are optional per account (they cost per AZ-hour): they keep AWS API traffic private and keep
# image pulls, credential and secret retrieval working when NAT egress is impaired.
module "endpoints" {
  source  = "terraform-aws-modules/vpc/aws//modules/vpc-endpoints"
  version = "6.9.0"

  vpc_id = module.vpc.vpc_id

  create_security_group      = length(var.interface_endpoints) > 0
  security_group_name_prefix = "${var.name}-vpce-"
  security_group_description = "HTTPS from inside the VPC to AWS interface endpoints"
  security_group_rules = {
    ingress_https = {
      description = "HTTPS from the VPC"
      cidr_blocks = [var.cidr]
    }
  }

  endpoints = merge(
    {
      s3 = {
        service         = "s3"
        service_type    = "Gateway"
        route_table_ids = concat(module.vpc.private_route_table_ids, module.vpc.database_route_table_ids)
        tags            = { Name = "${var.name}-s3" }
      }
    },
    {
      for service in var.interface_endpoints : replace(service, ".", "_") => {
        service             = service
        private_dns_enabled = true
        subnet_ids          = module.vpc.private_subnets
        tags                = { Name = "${var.name}-${service}" }
      }
    }
  )

  tags = var.tags
}
