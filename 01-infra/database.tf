# 数据库：TencentDB for MySQL + 备份策略
# 考点：架构模式 / 参数调优 / 备份恢复 / 只读实例分担报表

resource "tencentcloud_mysql_instance" "main" {
  instance_name     = "${local.name}-mysql"
  mysql_version     = "8.0"
  mem_size          = 4000
  volume_size       = 200
  availability_zone = "${var.region}-1"
  root_password     = var.db_password
  vpc_id            = tencentcloud_vpc.main.id
  subnet_id         = tencentcloud_subnet.app[0].id
  intranet_port     = 3306
  # 高可用版：主备跨可用区，单 AZ 故障自动切换
  security_groups = [tencentcloud_security_group.app.id]
  tags            = merge(local.tags, { role = "db" })

  parameters = {
    # 慢查询必须开：没有慢日志，DBbrain 的慢 SQL 分析就是空的
    slow_query_log          = "ON"
    long_query_time         = "1"
    max_connections         = "3000"
    innodb_buffer_pool_size = "2684354560"
  }
}

resource "tencentcloud_mysql_backup_policy" "main" {
  mysql_id                = tencentcloud_mysql_instance.main.id
  backup_model            = "physical"
  backup_method           = "auto"
  backup_time             = "02:00-04:00"
  backup_retention_period = 30
  # 备份不验证 = 没有备份。这条策略决定「恢复演练」能不能做到
  binlog_standby_days = 7
}
