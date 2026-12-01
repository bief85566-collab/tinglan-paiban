#!/bin/bash
cd "$(dirname "$0")"
echo "正在逐条测试 40 条规则（每条一个违规例 + 一个正常例），不会改动你的数据……"
python3 tests/test_rules.py
echo
echo "结果表：结果/规则测试结果.csv"
read -r -p "按回车关闭"
