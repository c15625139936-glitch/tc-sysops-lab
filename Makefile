.PHONY: all test slo infra db logs alert cam drill clean

all:            ## 一键全验收
	sh scripts/run_all.sh

test:
	python3 tests/test_all.py

slo:
	python3 06-drill/gen_traffic.py --out data/fault.jsonl --days 3 --per-minute 8 --fault-minutes 60
	-python3 00-slo/slo.py data/fault.jsonl

infra:
	python3 01-infra/check_refs.py 01-infra/

db:
	python3 02-db/make_slowlog.py --out data/mysql-slow.log
	python3 02-db/slowlog_analyze.py data/mysql-slow.log

logs:
	python3 03-logs/etl_desensitize.py 03-logs/samples/access.log -o data/access.clean.log

alert:
	-python3 04-observe/lint_rules.py 04-observe/alert_rules.json --slo 00-slo/config/slo.json

cam:
	-python3 05-automation/lint_cam.py 05-automation/cam_policies/

clean:
	rm -rf data __pycache__
