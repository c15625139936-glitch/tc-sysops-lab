# 计算：两台 CVM 跨可用区 + CLB 挂载
# 考点：实例生命周期 / 启动模板与镜像 / 健康检查与网络路径

resource "tencentcloud_instance" "app" {
  count                      = 2
  instance_name              = "${local.name}-app-${count.index}"
  availability_zone          = "${var.region}-${count.index + 1}"
  image_id                   = var.app_image_id
  instance_type              = var.app_instance_type
  system_disk_type           = "CLOUD_PREMIUM"
  system_disk_size           = 50
  vpc_id                     = tencentcloud_vpc.main.id
  subnet_id                  = tencentcloud_subnet.app[count.index].id
  security_groups            = [tencentcloud_security_group.app.id]
  internet_max_bandwidth_out = 0 # 应用机不出公网：出网走 NAT，入网走 CLB
  orderly_security_group     = true
  tags                       = merge(local.tags, { role = "app" })
}

resource "tencentcloud_clb_instance" "ingress" {
  clb_name     = "${local.name}-clb"
  network_type = "OPEN"
  vpc_id       = tencentcloud_vpc.main.id
  subnet_id    = tencentcloud_subnet.app[0].id
  tags         = local.tags
}

resource "tencentcloud_clb_listener" "http" {
  clb_id                    = tencentcloud_clb_instance.ingress.id
  listener_name             = "http-8080"
  port                      = 8080
  protocol                  = "HTTP"
  health_check_switch       = true
  health_check_interval     = 10
  health_check_time_out     = 3
  health_check_health_num   = 3
  health_check_unhealth_num = 3
  health_check_path         = "/healthz"
  health_check_domain       = "internal.sysops.lab"
  session_expire_time       = 30
}

resource "tencentcloud_clb_attachment" "app" {
  clb_id      = tencentcloud_clb_instance.ingress.id
  listener_id = tencentcloud_clb_listener.http.id
  targets {
    instance_id = tencentcloud_instance.app[0].id
    port        = 8080
    weight      = 50
  }
  targets {
    instance_id = tencentcloud_instance.app[1].id
    port        = 8080
    weight      = 50
  }
}
