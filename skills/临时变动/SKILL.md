---
name: 临时变动
description: 员工请假、顾客迟到或超时、新增预约、工位不可用时，怎么算方案、怎么推荐；Harness 版先 event 只算，再提交 apply_plan 待确认。
---
# 临时变动

## 1. 先把话拆成参数
请假必须知道：员工、哪一天、**全天 / 上午 / 下午**。
迟到 / 超时必须知道：预约编号、**分钟数**。
新增预约必须知道：哪一天、几点、什么项目。
工位不可用必须知道：哪个工位、哪一天。

缺任何一项，先问，不要自己假设（尤其不要默认全天）。

## 2. 只算不改
```bash
python3 paiban.py event <dataset> leave E02 周四 全天
python3 paiban.py event <dataset> late A0037 20
python3 paiban.py event <dataset> overrun A0037 20
python3 paiban.py event <dataset> add 周三 14:00 复测
python3 paiban.py event <dataset> room W01 周三
```
输出里有每个方案的成本、内容，还有两行关键结论：
- `【检验】`：程序把受影响预约的所有可行安排都试了一遍，说明推荐方案是不是最低成本、硬规则是否全过。
- `【稳不稳】`：权重变到多少，推荐会换。

把这两行**原样**告诉店长，不要自己改写成“应该没问题”。

## 3. 提交待确认
店长选定方案（比如“用 A”）之后：
```bash
python3 agent_cli.py propose --dataset S01-20261116 \
  --apply-plan 'A|按【检验】推荐，成本最低' \
  --event 'leave E02 周四 全天'
```
`--event` 必须和刚才算的那句一模一样，程序会重新算一遍再核对。

- 方案里写“需员工同意改班”的，提醒店长先征得员工同意。
- 所有方案都违反硬规则：不推荐任何一个，请店长人工处理（比如调午休、改约）。
- 提交后告诉店长去网页点采纳；不要自己 apply。

## 4. 半天假
上午 / 下午请假按实际在岗时间算工时；程序会处理，不要手算。

## 5. 加急插单（W9）
店长说“有一单复测要加急”：用 `python3 paiban.py urgent <dataset> 复测 [C099]` 找这一周最早能插进去的时间（不动别人的预约），把最早几个时间告诉店长；店长选定后走网页确认。编号 `U` 开头。

python3 paiban.py event <dataset> cancel A0037        # 顾客取消已排好的预约：释放时段，输出【补位】候选
