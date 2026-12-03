# -*- coding: utf-8 -*-
"""
¥10 vs ¥20 解锁对照回测 (2026-12-03) —— 只出报告, 不改生产、不上线
问题: 把单票预算从 ¥1000(≤¥10) 提到 ¥2000(≤¥20) 后, 同一 49 支池、同一策略,
      PF/胜率/单笔 是否真的改善? 用数据坐实"B 方案(加钱解锁高价票域)"是否有效。

预注册裁决标准 (写死, 跑前即定):
  - 若 cap=20 组 PF >= cap=10 组 PF 且 cap=20 组 PF >= 1.0 → 判定"解锁有效", 支持 B 方案。
  - 否则 → 判定"解锁无效", 如实报告, 不硬凑结论。

口径: 复用 wf_csi300_cheap_compare 引擎 (prep/signal_mask/backtest/fetch_daily)。
      同一池子、同一策略、同一期间, 仅 price_cap 不同 (10 vs 20)。
      注意: 这是"信号可买票域"的对照, 非"分组"对照, 更贴近真实执行。
"""
import sys, os, time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.chdir(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from data.universe import get_universe
from wf_csi300_cheap_compare import backtest, fetch_daily


def main():
    print("=" * 64)
    print("  ¥10 约束 vs ¥20 解锁 对照回测 (同池同策略)")
    print("=" * 64)

    codes = get_universe()
    pool = {}
    skip = []
    for c in codes:
        d = fetch_daily(c)
        if d is not None and len(d) > 250:
            pool[c] = d
        else:
            skip.append(c)
    print(f"\n  回测数据: {len(pool)} 支 / 跳过 {len(skip)} 支")

    # 预注册: 跑之前就写明裁决标准
    print("\n  [预注册裁决] cap20.PF >= cap10.PF 且 cap20.PF >= 1.0 → 解锁有效")

    res10 = backtest(pool, price_cap=10, label="cap10(≤¥10)")
    res20 = backtest(pool, price_cap=20, label="cap20(≤¥20)")
    res_all = backtest(pool, price_cap=None, label="cap∞(不限价)")

    def fmt(r):
        return (f"交易{r['trades']} 胜率{r['winrate']}% PF={r['pf']} "
                f"单笔{r['avg_ret']}% 回撤{r['maxdd']}%")

    print(f"\n  ≤¥10 (现状):      {fmt(res10)}")
    print(f"  ≤¥20 (解锁B方案): {fmt(res20)}")
    print(f"  不限价 (参考):     {fmt(res_all)}")

    # 裁决
    verdict = (res20['pf'] >= res10['pf']) and (res20['pf'] >= 1.0)
    print(f"\n  裁决: {'✅ 解锁有效 (支持B方案)' if verdict else '❌ 解锁无效 (不支持B方案)'}")

    now = time.strftime("%Y-%m-%d")
    md = f"""# ¥10 vs ¥20 解锁对照回测 ({now})

> 性质: **只出报告, 不改生产池、不上线**。

## 问题
把单票预算从 ¥1000(≤¥10) 提到 ¥2000(≤¥20) 后, 同一 49 支池、同一策略, 表现是否改善?
用于验证"B 方案(本金 1万→2万、单票 ¥1000→¥2000、解锁 ¥20 票域)"是否值得执行。

## 预注册裁决标准 (跑前写死)
- 若 cap20.PF >= cap10.PF **且** cap20.PF >= 1.0 → 解锁有效。
- 否则 → 解锁无效。

## 结果 (同池同策略同期间, 仅 price_cap 不同)
| 指标 | ≤¥10 (现状) | ≤¥20 (B方案) | 不限价 (参考) |
|---|---|---|---|
| 交易数 | {res10['trades']} | {res20['trades']} | {res_all['trades']} |
| 胜率 | {res10['winrate']}% | {res20['winrate']}% | {res_all['winrate']}% |
| PF | {res10['pf']} | {res20['pf']} | {res_all['pf']} |
| 单笔均值 | {res10['avg_ret']}% | {res20['avg_ret']}% | {res_all['avg_ret']}% |
| 最大回撤 | {res10['maxdd']}% | {res20['maxdd']}% | {res_all['maxdd']}% |

## 裁决
{'✅ **解锁有效** — cap20 的 PF 不低于 cap10 且 >=1.0, 支持 B 方案(本金 2万/单票¥2000/解锁¥20票域)。' if verdict else '❌ **解锁无效** — cap20 未能带来 PF 改善或未转正, B 方案在当前池内无数据支撑。'}

## 口径与局限
1. 这是"信号可买票域"对照(price_cap 过滤), 非"分组"对照, 更贴近真实执行: 池子不变, 只是"能买的上限价"从 ¥10 抬到 ¥20。
2. cap=20 新增可买的票 = 池内 ¥10~20 区间 11 支(平安银行/隆基绿能/东方盛虹/中信特钢/上海电力/大华/海螺水泥/兴业银行/三一重工/广发证券/金风科技), 其中含光伏/新能源/地产链等此前讨论拟剔除的行业。
3. 本实验仅证明"解锁是否带来 PF 变化", 不涉及"是否剔除坏行业"; 若同时剔坏行业+解锁, 需另跑联合回测。
4. 回测为固定参数全期信号回放, 与生产 walk-forward 不同, 仅作横向对照。
"""
    fp = f"reports/wf_pricecap_verify_{now}.md"
    with open(fp, "w", encoding="utf-8") as f:
        f.write(md)
    print(f"\n  报告已写: {fp}")


if __name__ == "__main__":
    main()
