# Runbook：磁盘使用率 &gt; 85%

## 先分清是哪种盘
- 系统盘满 → 日志/临时文件/内核转储，最常见
- 数据盘满 → 业务数据增长或未清理的备份

```bash
du -xh --max-depth=1 / 2>/dev/null | sort -h | tail -10
journalctl --disk-usage
```

## 处置优先级
1. **先扩后清**：在线扩容比删文件安全（删错不可逆）。CBS 支持在线扩容。
2. 再清：`journalctl --vacuum-size=500M`、应用日志按天切分并压缩
3. 最后才是删业务文件 —— 且必须先备份

## 预防
- 日志轮转 + 上报 CLS 后本地只留 3 天
- 磁盘 80% 就 ticket，85% 起再升 page（两级，不要只有一级）
