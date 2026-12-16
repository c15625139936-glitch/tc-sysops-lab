variable "region" {
  type    = string
  default = "ap-guangzhou"
}

variable "env" {
  type    = string
  default = "lab"

  validation {
    condition     = contains(["lab", "staging", "prod"], var.env)
    error_message = "env 只能是 lab / staging / prod。"
  }
}

variable "vpc_cidr" {
  type    = string
  default = "10.20.0.0/16"
}

variable "app_instance_type" {
  type    = string
  default = "S5.MEDIUM4"
}

variable "app_image_id" {
  type        = string
  description = "TencentOS Server 或 Ubuntu 镜像 ID，按地域不同要在控制台查"
  default     = "img-9qabwvbn"
}

variable "db_password" {
  type      = string
  sensitive = true
  default   = "ChangeMe_2026#lab"
}

locals {
  name = "sysops-${var.env}"
  # 标签是成本分摊和批量运维的抓手：没有标签的资源，月底没人认领
  tags = {
    env     = var.env
    project = "sysops-lab"
    owner   = "order-team"
    cost    = "order-api"
  }
}
