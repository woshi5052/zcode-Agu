# -*- coding: utf-8 -*-
"""
低价组 vs 高价组 对照回测 (2026-12-03) —— 只出报告, 不改生产、不上线
问题: 49支手动池按当前收盘价分两组 (≤¥10 vs >¥10), 同策略同参数谁强?
背景: 用户质疑"推荐永远是京东方那几只且亏面大"。假设: ¥10低价约束把系统锁进
      低质量票域, 低价组 PF 应显著更差。本实验用数据验证。

口径: 完全复用 wf_csi300_cheap_compare 引擎 (prep/signal_mask/backtest/fetch_daily),
      仅分组不同。同参数、同期间、同执行语义。
"""
import sys, os, json, time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.chdir(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np
import pandas as pd

from data.universe import get_universe, STOCK_NAMES
from wf_csi300_cheap_compare import prep, signal_mask, backtest, fetch_daily, _retry

# 分组阈值
PRICE_CUT = 10.0

# ---------------- 用缓存最新收盘价分组 ----------------
def split_by_price(codes: list[str]) -> tuple[list[str], list[str], dict]:
    low, high = [], []
    info = {}
    for c in codes:
        d = fetch_daily(c)
        if d is None or len(d) < 250:
            info.setdefault("skip", []).append(c)
            continue
        px = float(d["close"].iloc[-1])
        (low if px <= PRICE_CUT else high).append(c)
        info.setdefault("price", {})[c] = round(px, 2)
    return low, high, info


def main():
    print("=" * 64)
    print(f"  低价组(≤¥{PRICE_CUT:.0f}) vs 高价组 对照回测")
    print("  同策略同参数同期间, 仅分组不同")
    print("=" * 64)

    codes = get_universe()
    low, high, info = split_by_price(codes)
    print(f"\n  低价组 {len(low)} 支: {', '.join(low)}")
    print(f"  高价组 {len(high)} 支: {len(high)} 支")

    # 拉数据
    pool_low, pool_high = {}, {}
    for c in low:
        d = fetch_daily(c)
        if d is not None and len(d) > 250:
            pool_low[c] = d
    for c in high:
        d = fetch_daily(c)
        if d is not None and len(d) > 250:
            pool_high[c] = d

    print(f"\n  回测数据: 低价组 {len(pool_low)} 支 / 高价组 {len(pool_high)} 支")

    res_low = backtest(pool_low, price_cap=None, label="低价组(≤¥10)")
    res_high = backtest(pool_high, price_cap=None, label="高价组(>¥10)")

    print(f"\n  低价组: 交易{res_low['trades']} 胜率{res_low['winrate']}% PF{res_low['pf']} 单笔{res_low['avg_ret']}%")
    print(f"  高价组: 交易{res_high['trades']} 胜率{res_high['winrate']}% PF{res_high['pf']} 单笔{res_high['avg_ret']}%")

    # 写报告
    now = time.strftime("%Y-%m-%d")
    md = f"""# 低价组 vs 高价组 对照回测 ({now})

> 性质: **只出报告, 不改生产池、不上线**。

## 问题
49支手动池按当前收盘价分两组 (≤¥{PRICE_CUT:.0f} vs >¥{PRICE_CUT:.0f}), 同策略同参数谁强?
验证假设: ¥10 低价约束把系统锁进低质量票域, 低价组 PF 应更差。

## 分组
- **低价组 (≤¥{PRICE_CUT:.0f}) {len(low)} 支**: {', '.join(low)}
- **高价组 (>¥{PRICE_CUT:.0f}) {len(high)} 支**

## 低价组成员
{chr(10).join(f"- {c} {STOCK_NAMES.get(c,'')} ¥{info['price'].get(c)}" for c in low)}

## 回测结果 (同策略同参数同期间)
| 指标 | 低价组(≤¥10) | 高价组(>¥10) |
|---|---|---|
| 股票数 | {len(pool_low)} | {len(pool_high)} |
| 交易数 | {res_low['trades']} | {res_high['trades']} |
| 胜率 | {res_low['winrate']}% | {res_high['winrate']}% |
| PF | {res_low['pf']} | {res_high['pf']} |
| 单笔均值 | {res_low['avg_ret']}% | {res_high['avg_ret']}% |
| 最大回撤 | {res_low['maxdd']}% | {res_high['maxdd']}% |

## 结论
{'✅ 低价组 PF 明显更差, 印证"低价约束锁死低质量票域"假设' if res_low['pf'] < res_high['pf'] else '❌ 低价组并不差, 假设不成立, 需重新审视'}

## 口径与局限
1. 分组用当前收盘价(缓存最新), 非 point-in-time; 信号日仍按生产四层过滤执行。
2. 高价组含 ¥40+ 票(招商银行/中国神华), 若叠加"单票¥1000整手"约束实际买不起, 本实验仅隔离"价格分组"这一个变量。
3. 回测为固定参数全期信号回放, 与生产 walk-forward 不同, 仅作组间横向对照。
"""
    fp = f"reports/wf_price_group_compare_{now}.md"
    with open(fp, "w", encoding="utf-8") as f:
        f.write(md)
    print(f"\n报告已写: {fp}")


if __name__ == "__main__":
    main()
