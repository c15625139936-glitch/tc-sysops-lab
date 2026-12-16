# 存储：COS（对象）+ CBS（块）+ 快照策略
# 考点：三大存储选型 / 快照与跨地域复制 / 「坑」与预防

resource "tencentcloud_cos_bucket" "logs" {
  bucket = "sysops-lab-logs-1250000000"
  acl    = "private"
  # 日志桶必须私有 + 开版本控制：误删和勒索是真实事故
  versioning_enable = true
  tags              = local.tags
}

resource "tencentcloud_cbs_storage" "data" {
  storage_name      = "${local.name}-data"
  storage_type      = "CLOUD_PREMIUM"
  storage_size      = 100
  availability_zone = "${var.region}-1"
  # 与实例同 AZ 才能挂载；跨 AZ 挂载是新手最常见的「找不到盘」
  tags = local.tags
}

resource "tencentcloud_cbs_snapshot_policy" "daily" {
  snapshot_policy_name = "${local.name}-daily"
  repeat_weekdays      = [1, 2, 3, 4, 5, 6, 7]
  repeat_hours         = [3]
  retention_days       = 7
}
