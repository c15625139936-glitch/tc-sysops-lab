output "vpc_id" {
  value = tencentcloud_vpc.main.id
}

output "clb_vip" {
  value = tencentcloud_clb_instance.ingress.vip
}

output "app_private_ips" {
  value = tencentcloud_instance.app[*].private_ip
}

output "mysql_intranet" {
  value = tencentcloud_mysql_instance.main.intranet_ip
}

output "verify_commands" {
  description = "建完之后用什么证明它真的对了"
  value = [
    "curl -s http://<clb_vip>:8080/healthz   # 两台都应 200，且轮流命中",
    "tccli cvm DescribeInstances --filters '[{\"Name\":\"tag:project\",\"Values\":[\"sysops-lab\"]}]'",
    "tccli cdb DescribeDBInstances --instance-ids <mysql_id>   # 看状态是否 running",
  ]
}
