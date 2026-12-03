# -*- coding: utf-8 -*-
"""季度换血机制 v2 (2026-12-03) —— 排名进出, 解决"永远跳不出去"的死循环

背景:
  用户核心担忧: "如果只剔不补, 推荐永远是那几只老票, 跳不出去。"
  历史教训: 扩池实验(49→100 PF 2.91→1.17; 全市场低价200 PF 1.03)证明"只加不汰"必失败。
  v1 教训: "等量替换 + 依赖掉队信号"会卡死在"汰旧0支→换血瘫痪"。

v2 机制 (抄 GitHub BigA + MomentumRotation 成熟范式):
  核心: 把"信号淘汰"改成"排名进出 + 池子上限末位淘汰"。
  - 淘汰端: 池内票按"统一质量分"排序, 每季度**强制**末位淘汰 ROTATE_N 支
            (即使没有票"掉队", 也挤掉相对最弱的, 永远有进有出)
  - 纳入端: 全市场候选按**同一质量分**排名, 取最强 ROTATE_N 支
  - 换血:   踢 N 支(末位) + 纳 N 支(最强), 池子恒定, 且只在新票分数 > 被挤掉票时生效
  - 防抖动: 连续掉队计数(连 2 个季度末位才淘汰) 可选, v2 先不做, 保持简单

========== 预注册裁决标准 (跑数据前写死, 不得事后修改) ==========
  换血后池 (R) 与 换血前池 (B) 同策略同参数同期间对照:
  PASS 条件 (全部满足才接受本次换血, 否则维持原池):
    R1: R 的 PF >= B 的 PF           (换血不得降低盈亏比)
    R2: R 的胜率 >= B 的胜率 - 2pp   (不许以胜率换PF)
    R3: R 的交易数 >= B 的交易数 - 10% (换血不得饿死信号)
  口径: 与 wf_csi300_cheap_compare 同引擎 (复用 prep/signal_mask/backtest/fetch_daily)。

性质: **只出报告 + 只生成"换血建议清单", 不直接改 DEFAULT_UNIVERSE**。
      用户确认建议后, 由用户/人工把清单写回 data/universe.py。
"""

import sys, os, json, time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.chdir(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np
import pandas as pd
import akshare as ak

from data.universe import get_universe, STOCK_NAMES
from wf_csi300_cheap_compare import prep, signal_mask, backtest, fetch_daily, _retry

# ---------------- 配置 ----------------
ROTATE_N = 4                   # 每季度强制换血 N 支 (末位淘汰 N + 纳新 N)
MIN_SPOT_AMT = 30_000_000      # 纳新流动性预筛: 当日成交额≥3000万

# 结构性失效行业关键词 (2026-12-03 与用户商定的剔除方向)
EXCLUDE_SECTOR_KEYWORDS = [
    "房地产", "地产", "水泥", "光伏", "风电", "电池",  # 地产链 + 新能源设备
    "白酒", "酒",                                     # 白酒
]


# ---------------- 统一质量分 (池内外可比) ----------------
def quality_score(d: pd.DataFrame) -> float:
    """给单支票打一个 0~1 的"质量分", 池内淘汰和池外纳新用同一个口径,
    这样末位淘汰 vs 最强纳入可以直接比较。

    构成 (与生产四层过滤同源, 但量化成连续分, 避免"过/不过"二元卡死):
      - 趋势方向 40%: Supertrend 多头=1, 空头=0 (滚动方向, 不用单日)
      - 均线位置 30%: 过去20日站上MA20的比例
      - 量能活力 20%: 近5日量比均值 (clip到0~1.5再归一)
      - 相对强弱 10%: 近20日涨幅 (clip到 -10%~+10% 再归一)
    """
    dd = prep(d)
    if len(dd) < 60:
        return 0.0
    recent = dd.tail(20)
    # 1) 趋势方向 (近20日 Supertrend 多头的天数占比)
    st_bull = float((dd["st_dir"] == 1).tail(20).mean())
    # 2) 均线位置 (近20日收盘>MA20 的比例)
    above_ma = float((recent["close"] > recent["ma20"]).mean())
    # 3) 量能活力 (近5日量比均值, 0~1.5 clip)
    vr = float(recent["vr"].tail(5).mean()) if recent["vr"].notna().any() else 0.0
    vr = min(max(vr, 0.0), 1.5) / 1.5
    # 4) 相对强弱 (近20日涨幅, -10%~+10% clip)
    ret20 = float(recent["close"].iloc[-1] / recent["close"].iloc[0] - 1)
    rs = min(max(ret20, -0.10), 0.10) / 0.10
    rs = (rs + 1) / 2  # 归一化到 0~1

    score = 0.40 * st_bull + 0.30 * above_ma + 0.20 * vr + 0.10 * rs
    return round(score, 4)


# ---------------- 纳新: 全市场扫描"新趋势票" ----------------
def scan_new_candidates() -> tuple[list[dict], dict]:
    """全A现货快照 → 排除失效行业/ST/北交所/流动性不足 → 拉日线 → 算质量分排名"""
    spot = _retry(lambda: ak.stock_zh_a_spot(), n=3)
    df = spot.copy()
    df["代码"] = df["代码"].astype(str).str.replace(r"^(sh|sz|bj)", "", regex=True).str.zfill(6)
    df = df[df["代码"].str.match(r"^(60|00|30)")]                          # 主板+创业板(天然剔北交所)
    df["最新价"] = pd.to_numeric(df["最新价"], errors="coerce")
    df["成交额"] = pd.to_numeric(df["成交额"], errors="coerce")
    df = df[(df["最新价"] > 0) & (df["成交额"] >= MIN_SPOT_AMT)]
    df = df[~df["名称"].astype(str).str.upper().str.contains("ST")]
    # 排除结构性失效行业 (新浪无行业字段, 用名称关键词兜底)
    df = df[~df["名称"].astype(str).apply(lambda n: any(k in n for k in EXCLUDE_SECTOR_KEYWORDS))]

    info = {"n_after_filter": len(df)}
    candidates = []
    for i, row in df.iterrows():
        code = row["代码"]
        d = fetch_daily(code)
        if d is None or len(d) < 250:
            continue
        # 必须是"近5日内新出买入信号"的新趋势, 且当前仍在多头
        dd = prep(d)
        m = signal_mask(dd, price_cap=None)
        if m.sum() == 0:
            continue
        last_sig_pos = int(np.flatnonzero(m.values)[-1])
        days_since = len(dd) - 1 - last_sig_pos
        if days_since > 5:
            continue
        sc = quality_score(d)
        if sc <= 0:
            continue
        candidates.append({
            "code": code, "name": str(row.get("名称", "")),
            "price": float(row["最新价"]),
            "days_since_signal": days_since,
            "score": sc,
        })
        if (i + 1) % 500 == 0:
            print(f"  [纳新扫描] {i+1}/{len(df)} 候选{len(candidates)}", flush=True)
    info["n_candidates"] = len(candidates)
    candidates.sort(key=lambda x: (-x["score"], x["days_since_signal"]))
    return candidates, info


# ---------------- 主流程 ----------------
def main():
    print("=" * 64)
    print("  季度换血机制 v2 (排名进出 + 池子上限末位淘汰)")
    print(f"  每季度强制换 {ROTATE_N} 支 | 失效行业黑名单: {EXCLUDE_SECTOR_KEYWORDS}")
    print("=" * 64)

    codes = get_universe()
    print(f"当前池: {len(codes)} 支")

    # ① 给池内票打质量分
    print("\n[① 池内评分] 扫描池内票质量分 ...")
    pool_scores = []
    for c in codes:
        d = fetch_daily(c)
        if d is None or len(d) < 250:
            continue
        sc = quality_score(d)
        pool_scores.append({"code": c, "name": STOCK_NAMES.get(c, ""), "score": sc})
    pool_scores.sort(key=lambda x: x["score"])  # 升序, 末位在前
    n_pool = len(pool_scores)
    print(f"  池内有效 {n_pool} 支, 质量分区间 [{pool_scores[0]['score']:.3f}, {pool_scores[-1]['score']:.3f}]")

    # ② 纳新扫描
    print("\n[② 纳新] 全市场扫描新趋势票 ...")
    new_cands, new_info = scan_new_candidates()
    print(f"  过滤后候选: {new_info.get('n_candidates', 0)} 支")
    for c in new_cands[:10]:
        print(f"    Top: {c['code']} {c['name']} 现价{c['price']} 质量分{c['score']}")

    # ③ 换血: 末位淘汰 N 支, 纳新最强 N 支 (只在新票质量分 > 末位时生效)
    print(f"\n[③ 换血] 末位淘汰 {ROTATE_N} 支 + 纳新最强 {ROTATE_N} 支 ...")
    out_codes = [r["code"] for r in pool_scores[:ROTATE_N]]
    # 保护: 新票质量分必须 > 被挤掉末位的质量分, 否则不换 (避免"为换而换"劣化)
    out_cutoff = pool_scores[ROTATE_N - 1]["score"] if n_pool >= ROTATE_N else 0
    qualified_in = [c for c in new_cands
                    if c["code"] not in codes and c["score"] > out_cutoff][:ROTATE_N]
    in_codes = [c["code"] for c in qualified_in]
    n_rotate = min(len(out_codes), len(in_codes))
    out_codes = out_codes[:n_rotate]
    in_codes = in_codes[:n_rotate]

    print(f"  末位淘汰候选: {', '.join(out_codes) if out_codes else '（无新票强于末位，不换）'}")
    print(f"  纳新候选:     {', '.join(in_codes) if in_codes else '（无）'}")
    print(f"  实际换血: {n_rotate} 支")

    rotated_pool = [c for c in codes if c not in out_codes] + in_codes

    # ④ 裁决: 回测对比 (复用引擎)
    print("\n[④ 裁决] 换血前 vs 换血后 同策略回测 ...")
    pool_before, pool_after = {}, {}
    for c in codes:
        d = fetch_daily(c)
        if d is not None and len(d) > 250:
            pool_before[c] = d
    for c in rotated_pool:
        d = fetch_daily(c)
        if d is not None and len(d) > 250:
            pool_after[c] = d

    res_b = backtest(pool_before, price_cap=None, label="换血前")
    res_a = backtest(pool_after, price_cap=None, label="换血后")

    print(f"\n  换血前: 交易{res_b['trades']} 胜率{res_b['winrate']}% PF{res_b['pf']}")
    print(f"  换血后: 交易{res_a['trades']} 胜率{res_a['winrate']}% PF{res_a['pf']}")

    r1 = res_a["pf"] >= res_b["pf"]
    r2 = res_a["winrate"] >= res_b["winrate"] - 2
    r3 = res_a["trades"] >= res_b["trades"] * 0.9
    verdict = "PASS" if (r1 and r2 and r3) else "FAIL"
    print(f"\n  预注册裁决: {verdict} (R1 PF {r1} / R2 胜率 {r2} / R3 交易数 {r3})")

    # 写报告
    now = time.strftime("%Y-%m-%d")
    bottom = pool_scores[:ROTATE_N]
    md = f"""# 季度换血机制报告 v2 ({now})

> 性质: **只出报告 + 换血建议, 未直接修改 DEFAULT_UNIVERSE**。

## 机制 (v2 排名进出)
池内票与全市场候选按**同一质量分**(趋势40%+均线30%+量能20%+相对强弱10%)排名。
每季度强制末位淘汰 {ROTATE_N} 支, 纳新最强 {ROTATE_N} 支 (仅在新票质量分 > 末位时才换)。
失效行业黑名单: {EXCLUDE_SECTOR_KEYWORDS}

## 池内末位 (质量分最低的 {ROTATE_N} 支)
{chr(10).join(f"- {r['code']} {r['name']} 质量分{r['score']}" for r in bottom) or '（无）'}

## 纳新候选 Top10 (近5日新出信号, 按质量分排名)
{chr(10).join(f"- {c['code']} {c['name']} 现价{c['price']} 质量分{c['score']} 信号{c['days_since_signal']}日前" for c in new_cands[:10]) or '（无）'}

## 回测裁决
| 指标 | 换血前 | 换血后 |
|---|---|---|
| 交易数 | {res_b['trades']} | {res_a['trades']} |
| 胜率 | {res_b['winrate']}% | {res_a['winrate']}% |
| PF | {res_b['pf']} | {res_a['pf']} |
| 单笔均值 | {res_b['avg_ret']}% | {res_a['avg_ret']}% |
| 最大回撤 | {res_b['maxdd']}% | {res_a['maxdd']}% |

- R1 PF不降: {'✅' if r1 else '❌'}
- R2 胜率不降>2pp: {'✅' if r2 else '❌'}
- R3 交易数不降>10%: {'✅' if r3 else '❌'}
- **裁决: {verdict}** → {'接受换血, 建议人工写回 universe.py' if verdict == 'PASS' else '维持原池'}

## 建议 (若 PASS)
- 移出: {', '.join(out_codes) or '无'}
- 换入: {', '.join(in_codes) or '无'}

## 口径与局限
1. 纳新用当前现货快照 → 生存偏差; 行业黑名单用名称关键词模糊匹配, 可能有漏网。
2. 回测为固定参数全期信号回放, 与生产 walk-forward 不同, 仅作池间横向对照。
3. 本脚本不写回 universe.py, 需用户确认后人工/我另行执行。
4. 质量分是"连续化"的替代四层过滤评分, 用于池间相对排名, 不等同生产买入信号。
"""
    fp_md = f"reports/pool_rotate_{now}.md"
    with open(fp_md, "w", encoding="utf-8") as f:
        f.write(md)
    print(f"\n报告已写: {fp_md}")


if __name__ == "__main__":
    main()
