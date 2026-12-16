terraform {
  required_version = ">= 1.5"

  required_providers {
    tencentcloud = {
      source  = "tencentcloudstack/tencentcloud"
      version = "~> 1.81"
    }
  }

  # 生产必须用远端 state + 加锁，本地 state 会在多人协作时互相覆盖。
  # 这里默认注释掉，是为了 `terraform validate` 能在无凭证、无存储桶的环境下跑通。
  # backend "cos" {
  #   bucket = "tfstate-1250000000"
  #   region = "ap-guangzhou"
  #   prefix = "sysops-lab/state"
  # }
}

provider "tencentcloud" {
  region = var.region
  # 凭证不要写进代码：用环境变量 TENCENTCLOUD_SECRET_ID / TENCENTCLOUD_SECRET_KEY
}
