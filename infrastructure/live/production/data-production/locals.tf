locals {
  account_group = "production"
  tags = merge({
    Project      = "voiceai"
    AccountGroup = local.account_group
    Layer        = "data-production"
    ManagedBy    = "terraform"
  }, var.extra_tags)
}
