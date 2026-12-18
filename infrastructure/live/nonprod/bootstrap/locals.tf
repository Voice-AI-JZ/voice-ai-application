locals {
  account_group = "nonprod"
  tags = merge({
    Project      = "voiceai"
    AccountGroup = local.account_group
    Layer        = "bootstrap"
    ManagedBy    = "terraform"
  }, var.extra_tags)
}
