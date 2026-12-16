# 网络：一个 VPC、两个子网（跨可用区）、两套安全组
# 考点：VPC 架构 / 安全组 vs 网络 ACL / 安全组用「引用」而不是写 IP

resource "tencentcloud_vpc" "main" {
  name       = local.name
  cidr_block = var.vpc_cidr
  tags       = local.tags
}

resource "tencentcloud_subnet" "app" {
  count             = 2
  name              = "${local.name}-app-${count.index}"
  vpc_id            = tencentcloud_vpc.main.id
  cidr_block        = cidrsubnet(var.vpc_cidr, 8, count.index)
  availability_zone = "${var.region}-${count.index + 1}"
  tags              = local.tags
}

# 公网入口只开 80/443；管理口不对公网开放，走堡垒机/云联网
resource "tencentcloud_security_group" "lb" {
  name        = "${local.name}-lb"
  description = "CLB 入口：只放 80/443"
  tags        = local.tags
}

resource "tencentcloud_security_group_rule" "lb_in" {
  for_each          = toset(["80", "443"])
  security_group_id = tencentcloud_security_group.lb.id
  type              = "ingress"
  protocol          = "tcp"
  port_range        = each.key
  cidr_ip           = "0.0.0.0/0"
  policy            = "accept"
  description       = "public http(s)"
}

resource "tencentcloud_security_group" "app" {
  name        = "${local.name}-app"
  description = "应用层：只接受来自 CLB 安全组的流量（不写 IP）"
  tags        = local.tags
}

# 关键点：源写「安全组 ID」而不是网段。CLB 扩容换 IP 时规则不用改，
# 也不会因为网段写宽了把整个 VPC 都放进来。
resource "tencentcloud_security_group_rule" "app_from_lb" {
  security_group_id        = tencentcloud_security_group.app.id
  type                     = "ingress"
  protocol                 = "tcp"
  port_range               = "8080"
  cidr_ip                  = "0.0.0.0/0"
  policy                   = "accept"
  description              = "from-clb"
  source_security_group_id = tencentcloud_security_group.lb.id
}
